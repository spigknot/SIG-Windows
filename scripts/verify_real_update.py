"""Teste real da seção 7.4 do UPDATE.md: atualização por sincronização do R2.

Baixa o diff publicado no R2 e o aplica com o `SigUpdater.exe` real numa CÓPIA
de uma instalação existente (por padrão `C:\\Program Files\\SIG`). A instalação
de origem nunca é modificada: o updater roda contra a cópia em `%TEMP%`.

Percorre exatamente o caminho que o app usa:

    sync_common.validate_sync_manifest   valida schema e assinatura digital
    sync_common.classify_sync_files      diff da instalação local x manifesto
    documents.download_github_url        download com retries
    SigUpdater.exe --sync-staged ...     aplica, valida a inicialização e relança

Uso:

    python scripts/verify_real_update.py [--install CAMINHO] [--work DIR]
                                         [--keep] [--timeout SEGUNDOS]
                                         [--candidate SHA256] [--receipt ARQUIVO]

Sem --candidate, valida o manifesto de produção. Com --candidate, lê somente
staging/<SHA256>.json, confere o hash dos bytes e usa o validador de candidato
de sync_r2. O recibo só pode ser pedido junto ao candidato e só é gravado novo,
em PASS, com as duas versões e o digest.

Saída: relatório linha a linha terminando em `RESULTADO: PASS` (exit 0) ou
`RESULTADO: FAIL` (exit 1).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
USER_AGENT = "SigUpdater/2.0 (+https://github.com/spigknot/SIG-Windows)"
DEFAULT_INSTALL = Path(r"C:\Program Files\SIG")

sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "updater_v2"))
sys.path.insert(0, str(ROOT / "scripts"))

from hidden_desktop import maybe_reexec_in_hidden_desktop
from sync_common import (
    R2_PUBLIC_HOST,
    SYNC_MANIFEST_MAX_BYTES,
    classify_sync_files,
    sha256_file,
    validate_sync_manifest,
)
from release import frozen_app_version
from harness import _stop_sig_processes

try:  # mesmo downloader do app; fallback para urllib se o import falhar
    from documents import download_github_url as _app_download
except Exception as exc:  # pragma: no cover - defensivo
    _app_download = None
    _DOWNLOAD_FALLBACK_REASON = str(exc)
else:
    _DOWNLOAD_FALLBACK_REASON = ""


def log(message: str) -> None:
    print(message, flush=True)


class VerificationError(RuntimeError):
    pass


def _candidate_argument(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise argparse.ArgumentTypeError("exige exatamente 64 dígitos hexadecimais minúsculos")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--install", type=Path, default=DEFAULT_INSTALL, help="instalação de origem (somente leitura)")
    parser.add_argument("--work", type=Path, default=Path(tempfile.gettempdir()) / "sig_real_update_test")
    parser.add_argument("--keep", action="store_true", help="não apagar a subpasta de trabalho no fim")
    parser.add_argument("--timeout", type=int, default=600, help="timeout do updater em segundos")
    parser.add_argument("--visible", action="store_true", help="executar na área de trabalho visível")
    parser.add_argument("--candidate", type=_candidate_argument,
                        help="SHA-256 do manifesto de ensaio em staging/<digest>.json, em vez do canal de produção")
    parser.add_argument("--receipt", type=Path,
                        help="novo arquivo de recibo para a promoção; permitido somente com --candidate e gravado só em PASS")
    return parser


def download(url: str, destination: Path) -> str:
    if _app_download is not None:
        return _app_download(url, destination)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response, destination.open("wb") as handle:
        shutil.copyfileobj(response, handle)
    return sha256_file(destination)


def _settings_path() -> Path:
    roaming = os.environ.get("APPDATA")
    if roaming:
        return Path(roaming) / "sig" / "settings.json"
    return Path.home() / "AppData" / "Roaming" / "SIG" / "settings.json"


def settings_hash() -> str:
    """SHA-256 completo do settings.json real; ``ausente`` distingue a falta do arquivo."""
    try:
        data = _settings_path().read_bytes()
    except FileNotFoundError:
        return "ausente"
    return hashlib.sha256(data).hexdigest()


def stop_copy_processes(target: Path) -> None:
    _stop_sig_processes(target)


def _read_manifest(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read(SYNC_MANIFEST_MAX_BYTES + 1)
    if not isinstance(body, (bytes, bytearray)):
        raise VerificationError("o manifesto não retornou bytes")
    if len(body) > SYNC_MANIFEST_MAX_BYTES:
        raise VerificationError("o manifesto excede o limite de tamanho")
    return bytes(body)


def _load_manifest(candidate: str | None) -> dict:
    if candidate is None:
        body = _read_manifest(f"https://{R2_PUBLIC_HOST}/sync_manifest.json")
        try:
            raw = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VerificationError("o manifesto de produção não contém JSON válido") from exc
        state = validate_sync_manifest(raw)
    else:
        # Import local: o canal de produção não depende do cliente de publicação/boto3.
        from sync_r2 import candidate_key, validate_candidate

        expected = f"staging/{candidate}.json"
        if candidate_key(candidate) != expected:
            raise VerificationError("chave do candidato fora do endereço staging esperado")
        body = _read_manifest(f"https://{R2_PUBLIC_HOST}/{expected}")
        # validate_candidate confere o SHA-256 dos bytes, a assinatura e as URLs
        # imutáveis; aqui só limitamos a leitura e construímos a URL fixa.
        state = validate_candidate(body, candidate)
    if (not isinstance(state, dict) or not isinstance(state.get("version"), str)
            or not re.fullmatch(r"\d{8}_\d{3}", state["version"])
            or not isinstance(state.get("files"), dict) or not state["files"]):
        raise VerificationError("manifesto normalizado inválido")
    files = state["files"]
    if any(not isinstance(entry, dict) or not isinstance(entry.get("sha256"), str)
           or not isinstance(entry.get("size"), int) or not isinstance(entry.get("github_url"), str)
           for entry in files.values()):
        raise VerificationError("entradas do manifesto normalizado inválidas")
    return state


def _version_tuple(value: str) -> tuple[int, int]:
    if not isinstance(value, str) or not re.fullmatch(r"\d{8}_\d{3}", value):
        raise VerificationError(f"versão inválida: {value!r}")
    date, number = value.split("_")
    return int(date), int(number)


def _require_origin_older(origin: str, destination: str) -> None:
    if _version_tuple(origin) >= _version_tuple(destination):
        raise VerificationError(f"a origem {origin} não é estritamente anterior à versão {destination}")


def _overlaps(first: Path, second: Path) -> bool:
    return first == second or first.is_relative_to(second) or second.is_relative_to(first)


def _real_sig_data_roots() -> tuple[Path, ...]:
    roots = []
    for variable in ("APPDATA", "LOCALAPPDATA"):
        if os.environ.get(variable):
            roots.append((Path(os.environ[variable]) / "sig").resolve())
    if not roots:
        roots.append((Path.home() / "AppData" / "Roaming" / "SIG").resolve())
    return tuple(dict.fromkeys(roots))


def _protected_paths(args: argparse.Namespace, install: Path) -> Path:
    """Recusa gravar na instalação/dados reais antes de tocar em rede ou arquivos."""
    work_base = args.work.expanduser().resolve()
    protected = (install, DEFAULT_INSTALL.resolve(), _settings_path().resolve(), *_real_sig_data_roots())
    if any(_overlaps(work_base, path) for path in protected):
        raise VerificationError("--work não pode coincidir nem se sobrepor à instalação ou aos dados reais do SIG")
    if args.receipt is not None:
        receipt = args.receipt.resolve()
        if args.receipt.exists() or args.receipt.is_symlink():
            raise VerificationError(f"recibo já existe e não será sobrescrito: {args.receipt}")
        if any(_overlaps(receipt, path) for path in protected):
            raise VerificationError("--receipt não pode ficar na instalação nem nos dados reais do SIG")
    return work_base


def _new_work_base(base: Path) -> tuple[Path, Path, bool]:
    """Cria uma subpasta exclusiva; nunca apaga nem reutiliza o diretório recebido."""
    if base.exists():
        if not base.is_dir():
            raise VerificationError("--work não é um diretório")
        created = False
    else:
        base.mkdir(parents=True, exist_ok=True)
        created = True
    try:
        run = Path(tempfile.mkdtemp(prefix="run-", dir=base))
    except Exception:
        if created:
            try:
                base.rmdir()
            except OSError:
                pass
        raise
    return run, base, created


def _isolated_environment(work: Path) -> dict[str, str]:
    environment = os.environ.copy()
    root = work / "isolated"
    for variable in ("APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        folder = root / variable.lower()
        folder.mkdir(parents=True, exist_ok=True)
        environment[variable] = str(folder)
    return environment


def _download_verified(url: str, destination: Path, entry: dict) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    reported = download(url, destination)
    if not destination.is_file():
        raise VerificationError(f"arquivo baixado ausente: {destination.name}")
    expected = str(entry["sha256"]).lower()
    size = destination.stat().st_size
    actual = sha256_file(destination)
    if size != entry["size"]:
        raise VerificationError(
            f"tamanho divergente em {destination.name}: {size} != {entry['size']}"
        )
    if actual != expected or not isinstance(reported, str) or reported.lower() != expected:
        raise VerificationError(f"SHA-256 divergente em {destination.name}: {actual} != {expected}")


def _write_receipt(path: Path, payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            created = True
            handle.write(text)
    except Exception:
        if created:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.receipt is not None and args.candidate is None:
        parser.error("--receipt só pode ser usado com --candidate")
    reexec_rc = maybe_reexec_in_hidden_desktop(visible=args.visible)
    if reexec_rc is not None:
        return reexec_rc

    install = args.install.resolve()
    state = None
    origin_before = ""
    settings_before = None
    work = target = base = None
    base_created = cleanup_ok = False
    passed = False
    try:
        if not (install / "sig.exe").is_file():
            raise VerificationError(f"instalação de origem inválida (sem sig.exe): {install}")
        work_base = _protected_paths(args, install)
        origin_before = frozen_app_version(install / "sig.exe")
        settings_before = settings_hash()
        log("[0] downloader: " + ("documents.download_github_url (mesma do app)" if _app_download
                                  else f"urllib ({_DOWNLOAD_FALLBACK_REASON})"))
        log("[0] hash settings.json antes: " + settings_before)
        state = _load_manifest(args.candidate)
        _require_origin_older(origin_before, state["version"])
        log(f"[2] manifesto validado: versao={state['version']} arquivos={len(state['files'])}")
        work, base, base_created = _new_work_base(work_base)
        target = work / "target"
        log(f"[1] copiando {install} -> {target} ...")
        shutil.copytree(install, target)
        log(f"[1] copiados {sum(1 for p in target.rglob('*') if p.is_file())} arquivos")
        log(f"[1] versao antes = {origin_before}")

        classification = classify_sync_files(target, state["files"])
        log(
            f"[3] diff: download={len(classification['download'])} remove={len(classification['remove'])} "
            f"unchanged={classification['unchanged']} total={classification['total']}"
        )
        for rel in classification["download"]:
            log(f"    baixar: {rel}")
        for rel in classification["remove"]:
            log(f"    remover: {rel}")

        staged = work / "staged"
        staged.mkdir(parents=True, exist_ok=True)
        for rel in classification["download"]:
            entry = state["files"][rel]
            _download_verified(entry["github_url"], staged.joinpath(*rel.split("/")), entry)
            log(f"[4] baixado e verificado: {rel} ({entry['size']} bytes)")

        removals = work / "removals.txt"
        removals.write_text(
            "\n".join(classification["remove"]) + ("\n" if classification["remove"] else ""), encoding="utf-8"
        )
        staged_updater = staged / "SigUpdater.exe"
        updater = staged_updater if staged_updater.is_file() else target / "SigUpdater.exe"
        log_file = target / "updater.log"
        # A cópia pode trazer o log de uma execução anterior; só vale o log desta rodada.
        log_file.unlink(missing_ok=True)
        command = [
            str(updater), "--sync-staged", str(staged), "--sync-removals", str(removals),
            "--sync-version", state["version"], "--target", str(target), "--log", str(log_file),
            "--startup-timeout", "12",
        ]
        log("[5] executando: " + " ".join(command))
        completed = subprocess.run(
            command, timeout=args.timeout, env=_isolated_environment(work)
        )
        log(f"[5] exit code do updater: {completed.returncode}")

        text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else ""
        ok_log = "Atualização aplicada e validada." in text
        after = frozen_app_version(target / "sig.exe")
        info_version = ""
        info = target / "build-info.json"
        if info.is_file():
            try:
                value = json.loads(info.read_text(encoding="utf-8"))
                info_version = str(value.get("version", "")) if isinstance(value, dict) else ""
            except (OSError, ValueError) as exc:
                info_version = f"erro: {exc}"
        post = classify_sync_files(target, state["files"])
        integrity_ok = (not post["download"] and not post["remove"]
                        and post["unchanged"] == post["total"])
        log(f"[6] log novo contem 'Atualizacao aplicada e validada.': {ok_log}")
        log(f"[6] versao depois = {after} | build-info.json = {info_version}")
        log(f"[6] integridade pos-update: igual={post['unchanged']} total={post['total']} "
            f"faltando={len(post['download'])} sobras={len(post['remove'])}")
        log("[6] trecho do updater.log:")
        for line in text.splitlines()[-6:]:
            log("      " + line)
        passed = (
            completed.returncode == 0
            and ok_log
            and after == state["version"]
            and info_version == state["version"]
            and integrity_ok
        )
    except Exception as exc:
        log(f"FALHOU: {exc}")
    finally:
        cleanup_ok = True
        if target is not None:
            try:
                stop_copy_processes(target)
                log("[7] copia encerrada")
            except Exception as exc:
                cleanup_ok = False
                log(f"FALHOU: não foi possível encerrar a cópia: {exc}")
        if work is not None and not args.keep:
            try:
                shutil.rmtree(work, ignore_errors=True)
                if work.exists():
                    raise OSError("restaram arquivos na pasta da rodada")
            except Exception as exc:
                cleanup_ok = False
                log(f"FALHOU: não foi possível limpar a pasta da rodada: {exc}")
            if base_created and base is not None:
                try:
                    base.rmdir()
                except OSError:
                    pass
        elif work is not None:
            log(f"[7] temporários preservados em {work}")

    if settings_before is not None:
        try:
            settings_after = settings_hash()
            log("[7] hash settings.json depois: " + settings_after)
            if settings_after != settings_before:
                passed = False
                log("FALHOU: settings.json real mudou durante a verificação")
        except Exception as exc:
            passed = False
            log(f"FALHOU: não foi possível conferir settings.json real depois: {exc}")
    if origin_before:
        try:
            origin_after = frozen_app_version(install / "sig.exe")
            log(f"[7] versao da instalacao de origem (intacta): {origin_after}")
            if origin_after != origin_before:
                passed = False
                log("FALHOU: a instalação de origem mudou durante a verificação")
        except Exception as exc:
            passed = False
            log(f"FALHOU: não foi possível conferir a instalação de origem depois: {exc}")
    passed = passed and cleanup_ok
    if passed and args.receipt is not None:
        receipt = {"candidate": args.candidate, "from_version": origin_before,
                   "version": state["version"], "passed": True}
        try:
            _write_receipt(args.receipt, receipt)
            log(f"[8] recibo gravado: {args.receipt}")
        except Exception as exc:
            passed = False
            log(f"FALHOU: não foi possível gravar o recibo novo: {exc}")
    log("RESULTADO: " + ("PASS" if passed else "FAIL"))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
