#!/usr/bin/env python3
"""Publica os modelos de ASR local no Cloudflare R2 (bucket `sig`, prefixo `asr-models/`).

Escopo FECHADO: este script só escreve sob ``asr-models/``. Nunca toca
``sync_manifest.json`` nem qualquer objeto do updater. Credenciais vêm de
``release/r2_config.json`` e nunca são impressas.

Fluxo:
1. gera/valida o WAV de benchmark canônico (16 kHz, mono, 16-bit, 160.000 frames);
2. confere tamanho e SHA-256 de TODOS os ativos locais antes de subir 1 byte;
3. upload idempotente com multipart (o ``encoder.data`` tem 2,37 GB — ETag/MD5
   não serve para comparar) e metadata ``sha256`` por objeto;
4. grava ``asr-models/manifest.json`` por último;
5. verifica a leitura pública (HEAD, Range 206 e SHA-256 dos pequenos).

Uso:
    python scripts/sync_asr_models_r2.py            # sobe o que mudou + verifica
    python scripts/sync_asr_models_r2.py --check    # só verifica o público
    python scripts/sync_asr_models_r2.py --quiet    # resumo de uma linha
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request
import wave

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEMP_DIR = pathlib.Path("E:/SIG2/SIG-WIN-ASR-TEMP")
BENCH_LOCAL = TEMP_DIR / "bench_10s.wav"
FLEURS_SOURCE = pathlib.Path("E:/SIG2/R05/t01/audio/10021311324523185658.wav")
FLEURS_SHA256 = "36fe5f6b7c9e613d467797c7ffdd2b473898d784250bdb37fcacbb99dd68ceaf"
PUBLIC_UA = "SIG-LocalASR/1.0 (+https://github.com/spigknot/SIG-Windows)"
BASE_PATH = "asr-models"
RUNTIME_PREFIX = "runtime/sherpa-onnx-v2.0.4-win-x64"


def _asset(model_id, category, engine, label, display, chunk_ms, requires_runtime, items):
    return {
        "model_id": model_id,
        "category": category,
        "engine": engine,
        "selector_label": label,
        "display_name": display,
        "chunk_ms": chunk_ms,
        "requires_runtime": requires_runtime,
        "files": [
            {"name": name, "local": local, "path": f"{category}/{model_id.replace('_', '-')}/{name}"
             if model_id not in {"qualcomm_parakeet_p"} else f"offline/qualcomm-parakeet-p/{name}",
             "size": size, "sha256": sha}
            for name, local, size, sha in items
        ],
    }


# (nome no manifesto, caminho local, bytes, sha256). A ordem é a de publicação.
MODELS = [
    _asset("qualcomm_parakeet_p", "offline", "qualcomm_ort", "Local (Qualcomm Parakeet)",
           "Qualcomm Parakeet", None, None, [
        ("encoder.onnx", "E:/SIG2/R07/t01/out/f1/p/encoder.onnx", 2897395,
         "5883383d7ba7659635eda52e0653cc16d42b4b371bcbaca4159690659cf2d19c"),
        ("encoder.data", "E:/SIG2/R07/t01/out/f1/p/encoder.data", 2369732120,
         "994019882d16cefc335c8e619c44dbb15a7bad6970761508d7f721a017ff5b12"),
        ("decoder.onnx", "E:/SIG2/R05/t01/models/qualcomm/parakeet_tdt-onnx-float/decoder_onnx/decoder.onnx", 36145,
         "4c64331c9a78a0c8bbf1437e37d49f97d52645da2e659f97f2beab9a9b945aad"),
        ("decoder.data", "E:/SIG2/R05/t01/models/qualcomm/parakeet_tdt-onnx-float/decoder_onnx/decoder.data", 48870400,
         "b85453f6a1bdae960f6cd9c0b361f3f5ef6b768a6db18f0b2423ca699983afc1"),
        ("joint.onnx", "E:/SIG2/R05/t01/models/qualcomm/parakeet_tdt-onnx-float/joint_onnx/joint.onnx", 6099,
         "4455d3bfb9d4c5cae22fe6992c01e75b10fa6fb0891b96b3af4b1af1fac9013f"),
        ("joint.data", "E:/SIG2/R05/t01/models/qualcomm/parakeet_tdt-onnx-float/joint_onnx/joint.data", 21019672,
         "527923f493b5679307b788f91a7c469a91decc0dffc75446854fbb09588041dd"),
        ("tokenizer.json", "E:/SIG2/R05/t01/models/nvidia/tokenizer.json", 1159960,
         "bd321b096832a3f270bd3b2a88823957920f1a5c5ada71114a26ea729d0cbe91"),
    ]),
    _asset("parakeet_v3_int8", "offline", "sherpa_offline", "Local (Parakeet v3)",
           "Parakeet v3", None, "sherpa_win_x64", [
        ("encoder.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/parakeet-v3-int8/encoder.int8.onnx", 652282294,
         "1afbe69c1ffdabee94755f42e4daf1d93549131a3da11356bda84fcef0f2c479"),
        ("decoder.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/parakeet-v3-int8/decoder.int8.onnx", 11845274,
         "0222a86147299d4dee90edf95b6d13827edb42ad8b7c9cf0b2582f030937c0b5"),
        ("joiner.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/parakeet-v3-int8/joiner.int8.onnx", 6355277,
         "cbd02f3696e9944970111fb439d9c3fd365a80374565f13f2b9c7007d253fc98"),
        ("tokens.txt", "E:/SIG2/BENCH-PC/t01/models/parakeet-v3-int8/tokens.txt", 93939,
         "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"),
    ]),
    _asset("tagarela_int8", "offline", "sherpa_offline", "Local (TAGARELA PT-BR)",
           "TAGARELA PT-BR", None, "sherpa_win_x64", [
        ("encoder.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/parakeet-tagarela-int8/encoder.int8.onnx", 652282302,
         "260aff7bf778b016b42385e186d88a57224bd6958001993dbb6070a9a75b6690"),
        ("decoder.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/parakeet-tagarela-int8/decoder.int8.onnx", 11845274,
         "6b77e877b1dc29ebead07c0f461a7385d1ac5f8eff5be6422fdddb390d4a9967"),
        ("joiner.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/parakeet-tagarela-int8/joiner.int8.onnx", 6355277,
         "eb365a33945103cb787aa849b344cbf2abc093b43211e3b969ff97be3fdfc0e4"),
        ("tokens.txt", "E:/SIG2/BENCH-PC/t01/models/parakeet-tagarela-int8/tokens.txt", 93939,
         "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"),
    ]),
    _asset("parakeet_ptbr_30s_int8", "offline", "ort_nemo_tdt",
           "Local (Parakeet PT-BR 30s)", "Parakeet PT-BR 30s", None, None, [
        ("encoder-model.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/parakeet-tdt-v3-ptBR-30s-int8/encoder-model.int8.onnx", 654315598,
         "2c5ebaa2c0a67ef05cc20e794a0d61006d4733054d1f469b42c2a9aad0e40710"),
        ("decoder_joint-model.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/parakeet-tdt-v3-ptBR-30s-int8/decoder_joint-model.int8.onnx", 18309430,
         "c6ff05fd0e7babc0fce036421d3cc7f979cb2e64e3a7afcab95b29b39bc03c5d"),
        ("nemo128.onnx", "E:/SIG2/BENCH-PC/t01/models/parakeet-tdt-v3-ptBR-30s-int8/nemo128.onnx", 139764,
         "a9fde1486ebfcc08f328d75ad4610c67835fea58c73ba57e3209a6f6cf019e9f"),
        ("vocab.txt", "E:/SIG2/BENCH-PC/t01/models/parakeet-tdt-v3-ptBR-30s-int8/vocab.txt", 93939,
         "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"),
        ("config.json", "E:/SIG2/BENCH-PC/t01/models/parakeet-tdt-v3-ptBR-30s-int8/config.json", 91,
         "6a2577a06b9de8dc201d08722d2fe8b27c5ba13cd5386ed3cf1edaa8807e7102"),
    ]),
    _asset("nemotron_560ms_int8", "streaming", "sherpa_streaming", "Local (Nemotron 560ms)",
           "Nemotron 560ms", 560, "sherpa_win_x64", [
        ("encoder.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/nemotron-560ms-int8/encoder.int8.onnx", 657601403,
         "012e9321373af99021415e0b0eb3ec827b4be3153be6f30d9b448fe65e896e68"),
        ("decoder.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/nemotron-560ms-int8/decoder.int8.onnx", 14978075,
         "19f9c98fc6d0a2c33a65a43b36fdb2e914c26c0aa9764be3aebc502a1e982fb0"),
        ("joiner.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/nemotron-560ms-int8/joiner.int8.onnx", 9504438,
         "4101c7c679a0bc30483794b27a059e34e79232aa2068d78d51231a22c8b0d7ce"),
        ("tokens.txt", "E:/SIG2/BENCH-PC/t01/models/nemotron-560ms-int8/tokens.txt", 131440,
         "729cc103155bafa785f9cd45746cd41cabe97eab7182fc04d594129587958f8a"),
    ]),
    _asset("nemotron_1120ms_int8", "streaming", "sherpa_streaming", "Local (Nemotron 1120ms)",
           "Nemotron 1120ms", 1120, "sherpa_win_x64", [
        ("encoder.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/nemotron-1120ms-int8/encoder.int8.onnx", 657601521,
         "2fff2166acaa535bd969fb223c1f0783d71029f143cb298bc54c2afe85abf772"),
        ("decoder.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/nemotron-1120ms-int8/decoder.int8.onnx", 14978075,
         "19f9c98fc6d0a2c33a65a43b36fdb2e914c26c0aa9764be3aebc502a1e982fb0"),
        ("joiner.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/nemotron-1120ms-int8/joiner.int8.onnx", 9504438,
         "4101c7c679a0bc30483794b27a059e34e79232aa2068d78d51231a22c8b0d7ce"),
        ("tokens.txt", "E:/SIG2/BENCH-PC/t01/models/nemotron-1120ms-int8/tokens.txt", 131440,
         "729cc103155bafa785f9cd45746cd41cabe97eab7182fc04d594129587958f8a"),
    ]),
    _asset("nemotron_320ms_int8", "streaming", "sherpa_streaming", "Local (Nemotron 320ms)",
           "Nemotron 320ms", 320, "sherpa_win_x64", [
        ("encoder.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/nemotron-320ms-int8/encoder.int8.onnx", 657601518,
         "f79c3fcc149f268b54b7d5754bdc2ba5c47c16b1fc70d15728a56f6efbf60ca5"),
        ("decoder.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/nemotron-320ms-int8/decoder.int8.onnx", 14978075,
         "19f9c98fc6d0a2c33a65a43b36fdb2e914c26c0aa9764be3aebc502a1e982fb0"),
        ("joiner.int8.onnx", "E:/SIG2/BENCH-PC/t01/models/nemotron-320ms-int8/joiner.int8.onnx", 9504438,
         "4101c7c679a0bc30483794b27a059e34e79232aa2068d78d51231a22c8b0d7ce"),
        ("tokens.txt", "E:/SIG2/BENCH-PC/t01/models/nemotron-320ms-int8/tokens.txt", 131440,
         "729cc103155bafa785f9cd45746cd41cabe97eab7182fc04d594129587958f8a"),
    ]),
]

RUNTIME_FILES = [
    ("sherpa-onnx-c-api.dll", "E:/SIG2/R20/t01/models/sherpa-nemo-bin/sherpa-onnx-c-api.dll", 5864960,
     "31e8f5556639c8688dee865499f7684f40751bf4b7ffbc506bfdd5d1181991e4"),
    ("onnxruntime.dll", "E:/SIG2/R20/t01/models/sherpa-nemo-bin/onnxruntime.dll", 17799168,
     "7f66f939a881baf4f46a2216496798edf4a1429878b646d12674aa62f27d8a25"),
    ("onnxruntime_providers_shared.dll", "E:/SIG2/R20/t01/models/sherpa-nemo-bin/onnxruntime_providers_shared.dll", 104960,
     "551d0e1fe4c227d8542314ba718d52f4379e0c7bfe729a37c59833a884e27b4d"),
]

# Limite para baixar o arquivo inteiro na verificação pública (o resto usa Range).
SMALL_FULL_CHECK = 8 * 1024 * 1024


def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_benchmark_wav(ffmpeg: pathlib.Path) -> dict:
    """Gera o WAV canônico de 10 s a partir do FLEURS público (CC-BY-4.0)."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    if not BENCH_LOCAL.is_file():
        if not ffmpeg.is_file():
            raise SystemExit(f"ffmpeg não encontrado: {ffmpeg}")
        if not FLEURS_SOURCE.is_file():
            raise SystemExit(f"FLEURS de origem não encontrado: {FLEURS_SOURCE}")
        if sha256_file(FLEURS_SOURCE) != FLEURS_SHA256:
            raise SystemExit("SHA-256 do FLEURS de origem divergiu — pare e reporte")
        import subprocess
        subprocess.run(
            [str(ffmpeg), "-y", "-i", str(FLEURS_SOURCE), "-t", "10.0", "-ar", "16000",
             "-ac", "1", "-c:a", "pcm_s16le", str(BENCH_LOCAL)],
            check=True, capture_output=True,
        )
        # O ffmpeg escreve um chunk LIST extra (78 bytes de header). O contrato
        # do benchmark é o WAV canônico de 44 bytes: regrava só os frames PCM.
        with wave.open(str(BENCH_LOCAL), "rb") as src:
            params = src.getparams()
            frames = src.readframes(params.nframes)
        with wave.open(str(BENCH_LOCAL), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(frames)
    with wave.open(str(BENCH_LOCAL), "rb") as check:
        params = check.getparams()
    size = BENCH_LOCAL.stat().st_size
    if (params.nchannels, params.sampwidth, params.framerate, params.nframes) != (1, 2, 16000, 160000):
        raise SystemExit(f"bench_10s.wav fora do contrato: {params}")
    if size != 320044:
        raise SystemExit(f"bench_10s.wav deveria ter 320044 bytes, tem {size}")
    return {"name": "bench_10s.wav", "path": "benchmark/bench_10s.wav",
            "duration_s": 10.0, "size": size, "sha256": sha256_file(BENCH_LOCAL)}


def all_local_entries(benchmark: dict):
    entries = []
    for model in MODELS:
        entries.extend(model["files"])
    entries.extend(
        {"name": name, "local": local, "path": f"{RUNTIME_PREFIX}/{name}", "size": size, "sha256": sha}
        for name, local, size, sha in RUNTIME_FILES
    )
    entries.append({**benchmark, "local": str(BENCH_LOCAL)})
    return entries


def validate_local(entries) -> None:
    problems = []
    for entry in entries:
        path = pathlib.Path(entry["local"])
        if not path.is_file():
            problems.append(f"ausente: {path}")
            continue
        size = path.stat().st_size
        if size != entry["size"]:
            problems.append(f"tamanho {path}: {size} != {entry['size']}")
            continue
        digest = sha256_file(path)
        if digest != entry["sha256"]:
            problems.append(f"sha256 {path}: {digest} != {entry['sha256']}")
    if problems:
        raise SystemExit("PRÉ-CHEQUE LOCAL FALHOU:\n  " + "\n  ".join(problems))


def build_manifest(benchmark: dict) -> dict:
    models = {}
    for model in MODELS:
        models[model["model_id"]] = {
            "category": model["category"],
            "engine": model["engine"],
            "requires_runtime": model["requires_runtime"],
            "display_name": model["display_name"],
            "selector_label": model["selector_label"],
            "total_bytes": sum(item["size"] for item in model["files"]),
            "files": [
                {"name": item["name"], "path": item["path"], "size": item["size"],
                 "sha256": item["sha256"]}
                for item in model["files"]
            ],
        }
        if model["chunk_ms"]:
            models[model["model_id"]]["chunk_ms"] = model["chunk_ms"]
    return {
        "schema": 1,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_path": BASE_PATH,
        "runtime": {
            "sherpa_win_x64": {
                "version": "2.0.4",
                "files": [
                    {"name": name, "path": f"{RUNTIME_PREFIX}/{name}", "size": size, "sha256": sha}
                    for name, _local, size, sha in RUNTIME_FILES
                ],
            }
        },
        "benchmark": {"bench_10s": benchmark},
        "models": models,
    }


def content_type(name: str) -> str:
    if name.endswith(".json"):
        return "application/json"
    if name.endswith(".wav"):
        return "audio/wav"
    if name.endswith(".txt"):
        return "text/plain; charset=utf-8"
    return "application/octet-stream"


def s3_client(cfg: dict):
    import boto3
    return boto3.client(
        "s3",
        endpoint_url=cfg["endpoint"],
        aws_access_key_id=cfg["access_key_id"],
        aws_secret_access_key=cfg["secret_access_key"],
        region_name="auto",
    )


def remote_matches(s3, bucket: str, key: str, size: int, sha256: str) -> bool:
    from botocore.exceptions import ClientError
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in {"404", "NoSuchKey", "NotFound"}:
            return False
        raise
    return (
        int(head.get("ContentLength") or -1) == int(size)
        and str((head.get("Metadata") or {}).get("sha256") or "").lower() == sha256.lower()
    )


def upload_all(cfg: dict, entries, manifest_bytes: bytes, quiet: bool) -> tuple[int, int]:
    from boto3.s3.transfer import TransferConfig
    s3 = s3_client(cfg)
    bucket = cfg["bucket"]
    transfer = TransferConfig(
        multipart_threshold=64 * 1024 * 1024,
        multipart_chunksize=64 * 1024 * 1024,
        max_concurrency=4,
    )
    uploaded = skipped = 0
    for index, entry in enumerate(entries, 1):
        key = f"{BASE_PATH}/{entry['path']}"
        if remote_matches(s3, bucket, key, entry["size"], entry["sha256"]):
            skipped += 1
            continue
        if not quiet:
            print(f"  upload {index}/{len(entries)} {key} ({entry['size']} bytes)", flush=True)
        s3.upload_file(
            str(entry["local"]), bucket, key,
            Config=transfer,
            ExtraArgs={
                "Metadata": {"sha256": entry["sha256"]},
                "ContentType": content_type(entry["name"]),
            },
        )
        uploaded += 1
    # Manifesto SEMPRE por último: o app só enxerga o conjunto completo.
    s3.put_object(
        Bucket=bucket, Key=f"{BASE_PATH}/manifest.json", Body=manifest_bytes,
        ContentType="application/json", Metadata={"sha256": hashlib.sha256(manifest_bytes).hexdigest()},
    )
    return uploaded, skipped


def _request(url: str, *, method: str = "GET", headers: dict | None = None, timeout: int = 60):
    req = urllib.request.Request(url, method=method, headers={"User-Agent": PUBLIC_UA, **(headers or {})})
    return urllib.request.urlopen(req, timeout=timeout)


def verify_public(public_base: str, manifest: dict, quiet: bool) -> None:
    base = f"{public_base.rstrip('/')}/{BASE_PATH}"
    with _request(f"{base}/manifest.json") as response:
        remote = json.loads(response.read().decode("utf-8"))
    if remote.get("schema") != 1 or remote.get("base_path") != BASE_PATH:
        raise SystemExit("manifesto público inválido (schema/base_path)")
    entries = []
    for runtime in (remote.get("runtime") or {}).values():
        entries.extend(runtime.get("files") or [])
    entries.extend((remote.get("benchmark") or {}).get("bench_10s", {}).get("files") or [])
    bench = (remote.get("benchmark") or {}).get("bench_10s")
    if bench:
        entries.append(bench)
    for model in (remote.get("models") or {}).values():
        entries.extend(model.get("files") or [])
    seen = set()
    checked = 0
    for entry in entries:
        key = entry["path"]
        if key in seen:
            continue
        seen.add(key)
        url = f"{base}/{key}"
        size = int(entry["size"])
        with _request(url, method="HEAD") as response:
            status = response.status
            length = int(response.headers.get("Content-Length") or -1)
            ranges = str(response.headers.get("Accept-Ranges") or "").lower()
        if status != 200 or length != size:
            raise SystemExit(f"HEAD público falhou {key}: HTTP {status} length={length} esperado={size}")
        if "bytes" not in ranges:
            raise SystemExit(f"HEAD público sem Accept-Ranges: bytes em {key}: {ranges!r}")
        if size <= SMALL_FULL_CHECK:
            digest = hashlib.sha256()
            with _request(url) as response:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            if digest.hexdigest() != str(entry["sha256"]).lower():
                raise SystemExit(f"SHA-256 público divergiu: {key}")
        else:
            try:
                with _request(url, headers={"Range": "bytes=0-65535"}) as response:
                    body = response.read()
                    if response.status != 206 or len(body) != 65536:
                        raise SystemExit(f"Range público falhou {key}: HTTP {response.status} bytes={len(body)}")
            except urllib.error.HTTPError as exc:
                raise SystemExit(f"Range público falhou {key}: HTTP {exc.code}") from exc
        checked += 1
        if not quiet:
            print(f"  ok {key}", flush=True)
    if not quiet:
        print(f"verificação pública: {checked} objetos OK")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="só verifica o manifesto público")
    parser.add_argument("--quiet", action="store_true", help="resumo de uma linha")
    args = parser.parse_args()

    cfg_path = ROOT / "release" / "r2_config.json"
    if not cfg_path.is_file():
        raise SystemExit("release/r2_config.json não encontrado")
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    missing = [k for k in ("endpoint", "access_key_id", "secret_access_key", "bucket", "public_base")
               if not cfg.get(k)]
    if missing:
        raise SystemExit(f"r2_config.json incompleto: {', '.join(missing)}")
    public_base = str(cfg["public_base"]).rstrip("/")

    if args.check:
        with _request(f"{public_base}/{BASE_PATH}/manifest.json") as response:
            manifest = json.loads(response.read().decode("utf-8"))
        verify_public(public_base, manifest, args.quiet)
        print("PASS: verificação pública do ASR local")
        return

    benchmark = ensure_benchmark_wav(ROOT / "dist" / "ffmpeg.exe")
    entries = all_local_entries(benchmark)
    if not args.quiet:
        print(f"pré-cheque local: {len(entries)} arquivos", flush=True)
    validate_local(entries)
    manifest = build_manifest(benchmark)
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    uploaded, skipped = upload_all(cfg, entries, manifest_bytes, args.quiet)
    verify_public(public_base, manifest, args.quiet)
    print(
        f"PASS: asr-models publicados bucket={cfg['bucket']} enviados={uploaded} "
        f"inalterados={skipped} objetos={len(entries) + 1}"
    )


if __name__ == "__main__":
    main()