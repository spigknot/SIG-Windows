#!/usr/bin/env python3
"""Publicação em duas fases no R2: --stage nunca troca o canal; --promote exige ensaio."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

from botocore.exceptions import BotoCoreError, ClientError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
import sync_common as common  # noqa: E402

KEY_PATH = ROOT / 'release' / 'update_private_key.pem'
BUCKET = 'sig'
BASE = 'https://' + common.R2_PUBLIC_HOST
PRODUCTION = 'sync_manifest.json'
# Atualizadores antigos rejeitam ffprobe.exe na raiz. A cópia em _internal/tools entra.
SYNC_EXCLUDED_TOP_LEVEL = {'ffprobe.exe'}


def snapshot(package: Path) -> dict[str, dict]:
    files = {}
    for path in sorted(package.rglob('*'), key=lambda item: item.as_posix().casefold()):
        relative = path.relative_to(package).as_posix()
        if relative.split('/', 1)[0] in SYNC_EXCLUDED_TOP_LEVEL:
            continue
        if common.is_sync_cache_artifact(relative):
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(package.resolve()):
            raise ValueError(f'link no pacote: {relative}')
        if path.is_file():
            files[relative] = {'sha256': common.sha256_file(path), 'size': path.stat().st_size}
    return files


def checked_package(package: Path, version: str) -> tuple[dict, float]:
    from release import build_content_snapshot, read_content_snapshots
    from release_validation import (frozen_app_version, validate_build_info, validate_package_layout,
                                    validate_runtime_assets, validate_updater_artifact)

    if not common.VERSION_RE.fullmatch(version) or package.name != 'package':
        raise ValueError('indique a versão YYYYMMDD_NNN e a pasta package/ do build')
    runtime = ROOT / 'scripts' / 'runtime_artifact.json'
    validate_package_layout(package)
    info = validate_build_info(package, ROOT, version, runtime_manifest_path=runtime)
    validate_runtime_assets(package, runtime)
    validate_updater_artifact(package, ROOT / 'scripts' / 'updater_artifact.json')
    if frozen_app_version(package / 'sig.exe') != version:
        raise ValueError('versão do executável divergente')
    if build_content_snapshot(package) != read_content_snapshots(ROOT).get(version):
        raise ValueError('pacote diverge do snapshot da release')
    files = snapshot(package)
    if files['vad_worker.py']['sha256'] != common.sha256_file(ROOT / 'src' / 'vad_worker.py'):
        raise ValueError('worker VAD divergente')
    return files, info['built_at']


def sign_manifest(manifest: dict) -> None:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    private_key = serialization.load_pem_private_key(KEY_PATH.read_bytes(), password=None)
    signature = private_key.sign(common.canonical_sync_manifest(manifest), padding.PKCS1v15(), hashes.SHA256())
    manifest['signature'] = base64.b64encode(signature).decode('ascii')


def candidate_key(digest: str) -> str:
    if not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('SHA-256 do candidato inválido')
    return f'staging/{digest}.json'


def make_candidate(files: dict, version: str, built_at: float) -> bytes:
    # Reexecutar o mesmo build produz os mesmos bytes, inclusive após uma interrupção.
    manifest = {
        'schema': common.SYNC_MANIFEST_SCHEMA,
        'version': version,
        'created_at': datetime.fromtimestamp(built_at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S%z'),
        'files': [{'path': path, **item, 'drive_id': '', 'github_url': f"{BASE}/objects/{item['sha256']}"}
                  for path, item in sorted(files.items())],
    }
    sign_manifest(manifest)
    return json.dumps(manifest, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def validate_candidate(body: bytes, digest: str) -> dict:
    if len(body) > common.SYNC_MANIFEST_MAX_BYTES or hashlib.sha256(body).hexdigest() != digest:
        raise ValueError('tamanho ou SHA-256 do manifesto de ensaio divergente')
    raw = json.loads(body.decode('utf-8'))
    state = common.validate_sync_manifest(raw)
    # O cliente ignora componentes futuros. O publicador não pode assinar extras silenciosamente.
    if len(state['files']) != len(raw['files']):
        raise ValueError('componente desconhecido no candidato')
    seen = set()
    for path, entry in state['files'].items():
        parts = path.split('/')
        if (parts[0] not in common.SYNC_MANAGED_TOP_LEVELS or path.casefold() in seen
                or any(not p or p.endswith((' ', '.')) or PureWindowsPath(p).is_reserved()
                       or re.search(r'[\\:"<>|?*\x00-\x1f]', p) for p in parts)):
            raise ValueError(f'caminho incompatível no candidato: {path}')
        seen.add(path.casefold())
        if entry['github_url'] != f"{BASE}/objects/{entry['sha256']}":
            raise ValueError(f'URL não imutável: {path}')
    return state


def _match_package(state: dict, files: dict) -> None:
    if {k: {'sha256': v['sha256'], 'size': v['size']} for k, v in state['files'].items()} != files:
        raise ValueError('manifesto de ensaio não corresponde ao pacote validado')


def _read_manifest(s3, key: str) -> tuple[bytes, str]:
    response = s3.get_object(Bucket=BUCKET, Key=key)
    with closing(response['Body']) as handle:
        body = handle.read(common.SYNC_MANIFEST_MAX_BYTES + 1)
    if len(body) > common.SYNC_MANIFEST_MAX_BYTES:
        raise ValueError('manifesto excede o limite de tamanho')
    return body, response['ETag']


def _create(s3, key: str, data: bytes, content_type: str) -> bool:
    # Um 412 só é aceito depois de reler e conferir o conteúdo no chamador.
    try:
        s3.put_object(Bucket=BUCKET, Key=key, Body=data, IfNoneMatch='*', ContentType=content_type,
                      ContentMD5=base64.b64encode(hashlib.md5(data).digest()).decode('ascii'))
        return True
    except ClientError as error:
        if error.response['Error']['Code'] not in ('PreconditionFailed', '412'):
            raise
        return False


def _objects(s3, files: dict, package: Path | None = None) -> int:
    """GET + SHA-256 de cada conteúdo único. Só o ensaio pode criar um objeto ausente."""
    unique = {item['sha256']: (name, item['size']) for name, item in files.items()}

    def check(digest: str) -> bool:
        name, size = unique[digest]
        key = 'objects/' + digest
        created = False
        try:
            response = s3.get_object(Bucket=BUCKET, Key=key)
        except ClientError as error:
            if package is None or error.response['Error']['Code'] not in ('NoSuchKey', '404'):
                raise
            # Fixar exatamente os bytes validados antes do PUT, não reabrir o arquivo depois.
            data = (package / name).read_bytes()
            if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f'arquivo mudou durante o ensaio: {name}')
            created = _create(s3, key, data, 'application/octet-stream')
            del data
            response = s3.get_object(Bucket=BUCKET, Key=key)
        sha = hashlib.sha256()
        count = 0
        with closing(response['Body']) as handle:
            while chunk := handle.read(1024 * 1024):
                count += len(chunk)
                sha.update(chunk)
                if count > size:
                    raise ValueError(f'objeto maior que o esperado: {name}')
        if count != size or sha.hexdigest() != digest:
            raise ValueError(f'objeto divergente, não sobrescrito: {name}')
        return created

    with ThreadPoolExecutor(max_workers=8) as pool:
        return sum(pool.map(check, unique))


def stage(s3, package: Path, files: dict, body: bytes) -> tuple[str, int]:
    digest = hashlib.sha256(body).hexdigest()
    _match_package(validate_candidate(body, digest), files)
    uploaded = _objects(s3, files, package)
    key = candidate_key(digest)
    _create(s3, key, body, 'application/json')
    if _read_manifest(s3, key)[0] != body:
        raise ValueError('candidato remoto divergente')
    return digest, uploaded


def promote(s3, files: dict, version: str, digest: str, receipt: dict) -> None:
    body, _ = _read_manifest(s3, candidate_key(digest))
    state = validate_candidate(body, digest)
    _match_package(state, files)
    current, etag = _read_manifest(s3, PRODUCTION)
    previous = common.validate_sync_manifest(json.loads(current))['version']
    if state['version'] != version or version <= previous:
        raise ValueError('versão divergente, repetida ou anterior à produção')
    if (not isinstance(receipt, dict) or receipt.get('passed') is not True
            or receipt.get('candidate') != digest or receipt.get('version') != version
            or receipt.get('from_version') != previous):
        raise ValueError('falta ensaio aprovado deste candidato a partir da versão em produção')
    _objects(s3, files)
    # Única escrita no canal público. Falhar, sem fallback, se o ETag mudou durante a conferência.
    s3.put_object(Bucket=BUCKET, Key=PRODUCTION, Body=body, IfMatch=etag,
                  ContentType='application/json', CacheControl='no-cache')
    if _read_manifest(s3, PRODUCTION)[0] != body:
        raise ValueError('produção não devolveu os bytes promovidos; conferir o canal antes de repetir')


def client():
    import boto3
    cfg = json.loads((ROOT / 'release' / 'r2_config.json').read_text(encoding='utf-8'))
    if (cfg['bucket'] != BUCKET or cfg['public_base'].rstrip('/') != BASE or not re.fullmatch(
            r'https://[a-z0-9]+(?:\.[a-z]+)?\.r2\.cloudflarestorage\.com/?', cfg['endpoint'])):
        raise ValueError('destino R2 diferente do SIG Windows')
    return boto3.client('s3', endpoint_url=cfg['endpoint'], region_name='auto',
                        aws_access_key_id=cfg['access_key_id'], aws_secret_access_key=cfg['secret_access_key'])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--stage', action='store_true', help='preparar candidato sem alterar produção')
    mode.add_argument('--promote', metavar='SHA256', help='promover os bytes do candidato ensaiado')
    parser.add_argument('--receipt', type=Path, help='recibo local do verify_real_update.py')
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--version', required=True)
    parser.add_argument('--quiet', action='store_true')
    args = parser.parse_args()
    if args.stage == (args.receipt is not None):
        parser.error('--receipt obrigatório somente com --promote')
    files, built_at = checked_package(args.package, args.version)
    if args.stage:
        body = make_candidate(files, args.version, built_at)
        digest, uploaded = stage(client(), args.package, files, body)
        unique = len({item['sha256'] for item in files.values()})
        if not args.quiet:
            print(f'Manifesto de ensaio: {BASE}/{candidate_key(digest)}')
        print(f'PASS: sync-r2 stage version={args.version} uploaded={uploaded} reused={unique-uploaded} '
              f'files={len(files)} candidate={digest}')
    else:
        receipt = json.loads(args.receipt.read_text(encoding='utf-8'))
        promote(client(), files, args.version, args.promote, receipt)
        print(f'PASS: sync-r2 promote version={args.version} candidate={args.promote} manifest={PRODUCTION}')


if __name__ == '__main__':
    try:
        main()
    except (BotoCoreError, ClientError, RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f'FAIL: sync-r2: {exc}')
