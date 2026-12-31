"""Failure-oriented integration harness for SigUpdaterV2."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from ctypes import wintypes
from pathlib import Path

try:
    from .updater import REQUIRED_RUNTIME_FILES, REQUIRED_UPDATE_FILES
except ImportError:  # direct invocation from the updater_v2 directory
    from updater import REQUIRED_RUNTIME_FILES, REQUIRED_UPDATE_FILES


ROOT = Path(__file__).resolve().parents[1]
REQUIRED_FILES = REQUIRED_UPDATE_FILES + REQUIRED_RUNTIME_FILES

_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _log_tail(path: Path, *, max_lines: int = 20, max_chars: int = 4000) -> str:
    """Return bounded diagnostics while keeping the complete log on disk."""
    if not path.is_file():
        return "log ausente"
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    tail = "\n".join(lines[-max_lines:])
    return tail[-max_chars:] if len(tail) > max_chars else tail


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _extract(source: Path, destination: Path) -> None:
    with zipfile.ZipFile(source) as archive:
        archive.extractall(destination)


def _hardlink_or_copy(src: str, dst: str) -> str:
    try:
        os.link(src, dst)
        return dst
    except OSError:
        return shutil.copy2(src, dst)


def _copy_tree_fast(source: Path, destination: Path) -> None:
    """Copia arvore com hard links NTFS (fallback automatico para copy2)."""
    shutil.copytree(source, destination, copy_function=_hardlink_or_copy)


def _zip_directory(
    source: Path,
    destination: Path,
    extras: dict[str, bytes] | None = None,
    *,
    replace: dict[str, bytes] | None = None,
) -> None:
    """Gera ZIP descartavel interno do harness com ZIP_STORED (sem recompressao)."""
    replacements = replace or {}
    written: set[str] = set()
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(source.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(source).as_posix()
            written.add(rel)
            if rel in replacements:
                archive.writestr(rel, replacements[rel])
            else:
                archive.write(path, rel)
        for name, data in replacements.items():
            if name not in written:
                archive.writestr(name, data)
        for name, data in (extras or {}).items():
            archive.writestr(name, data)


def _minimal_zip(destination: Path, missing: set[str] | None = None, extras: dict[str, bytes] | None = None) -> None:
    missing = missing or set()
    with zipfile.ZipFile(destination, "w") as archive:
        for relative in REQUIRED_FILES:
            if any(relative == item or relative.startswith(item + "/") for item in missing):
                continue
            archive.writestr(relative, b"fixture")
        archive.writestr("vad_deps/fixture.txt", b"fixture")
        for name, data in (extras or {}).items():
            archive.writestr(name, data)


def _start_holder(seconds: int):
    return subprocess.Popen(
        [sys.executable, "-c", f"import time; time.sleep({seconds})"],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _stop_sig_processes(install_root: Path) -> None:
    """Encerra instancias de `install_root/sig.exe` via Win32 ctypes (sem PowerShell)."""
    if os.name != "nt":
        return
    target = os.path.normcase(os.path.normpath(str(install_root / "sig.exe")))
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == _INVALID_HANDLE_VALUE:
        return
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return
        buf = ctypes.create_unicode_buffer(1024)
        while True:
            if entry.szExeFile.casefold() == "sig.exe":
                handle = kernel32.OpenProcess(
                    _PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_TERMINATE,
                    False,
                    entry.th32ProcessID,
                )
                if handle:
                    try:
                        size = wintypes.DWORD(len(buf))
                        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                            candidate = os.path.normcase(os.path.normpath(buf.value))
                            if candidate == target:
                                kernel32.TerminateProcess(handle, 1)
                                kernel32.WaitForSingleObject(handle, 3000)
                    finally:
                        kernel32.CloseHandle(handle)
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)


def _run_helper(updater: Path, package: Path, target: Path, log: Path, **options) -> int:
    timeout = options.pop("timeout", 180)
    if options.pop("sync", False):
        command = [
            str(updater),
            "--sync-staged",
            str(options.pop("staged")),
            "--sync-removals",
            str(options.pop("removals")),
            "--target",
            str(target),
            "--log",
            str(log),
            "--startup-timeout",
            str(options.pop("startup_timeout", 12)),
        ]
    else:
        command = [
            str(updater),
            "--zip",
            str(package),
            "--target",
            str(target),
            "--pid",
            str(options.pop("pid", 0)),
            "--log",
            str(log),
        ]
        for name, value in options.items():
            command.extend([f"--{name.replace('_', '-')}", str(value)])
    # Isola %LOCALAPPDATA% por target: cada cenario tem seu proprio
    # _transaction_root() no mesmo volume, evitando que _recover_interrupted_transactions
    # de um updater remova o staged/ de outro cenario ainda em extracao.
    local_app_data = target.parent / f".localappdata-{target.name}"
    local_app_data.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["LOCALAPPDATA"] = str(local_app_data)
    result = subprocess.run(
        command,
        check=False,
        timeout=timeout,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode


def _assert_rejected(
    updater: Path,
    package: Path,
    target: Path,
    workspace: Path,
    label: str,
    **options,
) -> None:
    before = _hash(target / "sig.exe") if (target / "sig.exe").is_file() else None
    log = workspace / f"{label}.log"
    code = _run_helper(updater, package, target, log, timeout=30, **options)
    if code == 0:
        raise AssertionError(f"cenário {label} foi aceito inesperadamente")
    if before is not None and _hash(target / "sig.exe") != before:
        raise AssertionError(f"cenário {label} alterou a instalação antes de falhar")


def _make_invalid_executable_zip(base_dir: Path, destination: Path) -> None:
    _zip_directory(
        base_dir,
        destination,
        replace={"sig.exe": b"not-a-windows-executable"},
    )


def _make_diff_zip(
    destination: Path,
    changes: dict[str, bytes],
    removidos: list[str],
) -> None:
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_STORED) as output:
        for name, data in changes.items():
            output.writestr(name, data)
        output.writestr(
            "removidos.txt",
            ("\n".join(removidos) + ("\n" if removidos else "")).encode(),
        )


def run(updater: Path, package_zip: Path, timeout: int = 180) -> list[str]:
    if not updater.is_file():
        raise AssertionError(f"updater V2 não encontrado: {updater}")
    if not package_zip.is_file():
        raise AssertionError(f"pacote base não encontrado: {package_zip}")

    workspace = Path(tempfile.mkdtemp(prefix="sig-updater-v2-harness-"))
    try:
        base = workspace / "base"
        _extract(package_zip, base)

        sig_bytes = (base / "sig.exe").read_bytes()
        removed_name = "_internal/assets/appwin.jpg"
        if not (base / removed_name).is_file():
            raise AssertionError("o pacote base não contém o arquivo de teste do diff")

        def _scenario_rejections_and_active() -> list[str]:
            preflight_target = workspace / "preflight-target"
            _copy_tree_fast(base, preflight_target)

            bad_internal = workspace / "missing-internal.zip"
            _minimal_zip(bad_internal, {"_internal"})
            _assert_rejected(updater, bad_internal, preflight_target, workspace, "missing-internal")

            bad_helper = workspace / "missing-updater.zip"
            _minimal_zip(bad_helper, {"SigUpdater.exe"})
            _assert_rejected(updater, bad_helper, preflight_target, workspace, "missing-updater")

            bad_portaudio = workspace / "missing-portaudio.zip"
            _minimal_zip(
                bad_portaudio,
                {"_internal/_sounddevice_data/portaudio-binaries/libportaudio64bit.dll"},
            )
            _assert_rejected(updater, bad_portaudio, preflight_target, workspace, "missing-portaudio")

            for label, extra in (
                ("forbidden-g", {"g/old.txt": b"bad"}),
                ("forbidden-mei", {"_MEI123/old.txt": b"bad"}),
                ("nested-dist", {"dist/sig.exe": b"bad"}),
                ("traversal", {"../outside.txt": b"bad"}),
            ):
                bad_layout = workspace / f"{label}.zip"
                _minimal_zip(bad_layout, extras=extra)
                _assert_rejected(updater, bad_layout, preflight_target, workspace, label)

            corrupt = workspace / "corrupt.zip"
            corrupt.write_bytes(b"not a zip")
            _assert_rejected(updater, corrupt, preflight_target, workspace, "corrupt-zip")

            wrong_target = workspace / "wrong-target"
            wrong_target.mkdir()
            (wrong_target / "personal.txt").write_text("do not replace", encoding="utf-8")
            _assert_rejected(updater, package_zip, wrong_target, workspace, "wrong-target")

            # O updater pode demorar para iniciar sob carga. O holder precisa
            # continuar vivo para o cenário de processo ativo ser de fato testado;
            # ele é encerrado no finally assim que a verificação termina.
            holder = _start_holder(60)
            try:
                _assert_rejected(
                    updater,
                    package_zip,
                    preflight_target,
                    workspace,
                    "process-active",
                    pid=holder.pid,
                    wait_timeout=1,
                )
                if holder.poll() is not None:
                    raise AssertionError("o holder terminou antes do teste de processo ativo")
            finally:
                if holder.poll() is None:
                    holder.terminate()
                    holder.wait(timeout=5)
            return [
                "pacotes incompletos, traversal, g, _MEI e dist foram rejeitados",
                "processo ativo foi bloqueado sem modificar a instalação",
            ]

        def _scenario_success() -> list[str]:
            success_target = workspace / "success-target"
            success_target.mkdir()
            marker = uuid.uuid4().hex
            success_zip = workspace / "success.zip"
            _zip_directory(
                base,
                success_zip,
                {"_internal/release-test-marker.txt": marker.encode()},
            )
            success_log = workspace / "success.log"
            success_holder = _start_holder(2)
            try:
                code = _run_helper(
                    updater,
                    success_zip,
                    success_target,
                    success_log,
                    pid=success_holder.pid,
                    timeout=timeout,
                )
            finally:
                if success_holder.poll() is None:
                    success_holder.terminate()
                    success_holder.wait(timeout=5)
                _stop_sig_processes(success_target)
            if code != 0:
                raise AssertionError(
                    f"sucesso retornou {code}; log={success_log}\n{_log_tail(success_log)}"
                )
            if (success_target / "_internal/release-test-marker.txt").read_text().strip() != marker:
                raise AssertionError("o pacote novo não foi instalado no cenário de sucesso")
            if "Atualização aplicada e validada." not in success_log.read_text(encoding="utf-8"):
                raise AssertionError("o log de sucesso não contém a validação final")
            return ["atualização onedir completa executou e iniciou o aplicativo"]

        def _scenario_rollback() -> list[str]:
            rollback_target = workspace / "rollback-target"
            _copy_tree_fast(base, rollback_target)
            old_hash = _hash(rollback_target / "sig.exe")
            invalid_zip = workspace / "invalid-executable.zip"
            _make_invalid_executable_zip(base, invalid_zip)
            rollback_log = workspace / "rollback.log"
            try:
                rollback_code = _run_helper(
                    updater,
                    invalid_zip,
                    rollback_target,
                    rollback_log,
                    startup_timeout=3,
                    timeout=timeout,
                )
            finally:
                _stop_sig_processes(rollback_target)
            rollback_text = rollback_log.read_text(encoding="utf-8", errors="replace")
            if rollback_code == 0:
                raise AssertionError("pacote com executável inválido foi aceito")
            if _hash(rollback_target / "sig.exe") != old_hash:
                raise AssertionError("rollback não restaurou o sig.exe original")
            if not (rollback_target / "_internal" / "python311.dll").is_file():
                raise AssertionError("rollback do pacote completo corrompeu o _internal")
            if "Rollback concluído" not in rollback_text:
                raise AssertionError("o log não confirma rollback")
            return ["falha de inicialização acionou rollback e restaurou a versão anterior"]

        def _scenario_diff() -> list[str]:
            diff_target = workspace / "diff-target"
            _copy_tree_fast(base, diff_target)
            diff_zip = workspace / "diff.zip"
            _make_diff_zip(
                diff_zip,
                {"sig.exe": sig_bytes, "_internal/diff-test-novo.txt": b"novo-conteudo"},
                [removed_name],
            )
            diff_log = workspace / "diff.log"
            diff_holder = _start_holder(2)
            try:
                code = _run_helper(
                    updater, diff_zip, diff_target, diff_log, pid=diff_holder.pid, timeout=timeout
                )
            finally:
                if diff_holder.poll() is None:
                    diff_holder.terminate()
                    diff_holder.wait(timeout=5)
                _stop_sig_processes(diff_target)
            if code != 0:
                raise AssertionError(
                    f"diff retornou {code}; log={diff_log}\n{_log_tail(diff_log)}"
                )
            if (diff_target / "_internal/diff-test-novo.txt").read_text() != "novo-conteudo":
                raise AssertionError("o diff não instalou o arquivo novo")
            if (diff_target / removed_name).exists():
                raise AssertionError("o diff não removeu o arquivo listado no removidos.txt")
            if (diff_target / "sig.exe").read_bytes() != sig_bytes:
                raise AssertionError("o diff não preservou o sig.exe aplicado")
            if not (diff_target / "_internal" / "python311.dll").is_file():
                raise AssertionError("o diff removeu arquivos intactos da instalação")
            if "Atualização aplicada e validada." not in diff_log.read_text(encoding="utf-8"):
                raise AssertionError("o log do diff não contém a validação final")

            for label, removidos_bad in (
                ("diff-forbidden-runtime", ["vad_worker.py"]),
                ("diff-traversal", ["../fora.txt"]),
                ("diff-absolute", ["C:/fora.txt"]),
                ("diff-mei", ["_MEI123/old.txt"]),
            ):
                bad_diff = workspace / f"{label}.zip"
                _make_diff_zip(bad_diff, {"sig.exe": sig_bytes}, removidos_bad)
                _assert_rejected(updater, bad_diff, diff_target, workspace, label)
            return [
                "diff incremental aplicou arquivos novos, removeu os listados e preservou os intactos",
                "removidos.txt malicioso foi rejeitado sem alterar a instalação",
            ]

        def _scenario_rollback_diff() -> list[str]:
            rollback_diff_target = workspace / "rollback-diff-target"
            _copy_tree_fast(base, rollback_diff_target)
            old_sig_hash = _hash(rollback_diff_target / "sig.exe")
            bad_diff_zip = workspace / "bad-diff.zip"
            _make_diff_zip(
                bad_diff_zip,
                {
                    "sig.exe": b"not-a-windows-executable",
                    "_internal/diff-test-novo.txt": b"novo",
                },
                [],
            )
            bad_diff_log = workspace / "bad-diff.log"
            try:
                bad_diff_code = _run_helper(
                    updater,
                    bad_diff_zip,
                    rollback_diff_target,
                    bad_diff_log,
                    startup_timeout=3,
                    timeout=timeout,
                )
            finally:
                _stop_sig_processes(rollback_diff_target)
            if bad_diff_code == 0:
                raise AssertionError("diff com executável inválido foi aceito")
            if _hash(rollback_diff_target / "sig.exe") != old_sig_hash:
                raise AssertionError("rollback do diff não restaurou o sig.exe original")
            if not (rollback_diff_target / "_internal" / "python311.dll").is_file():
                raise AssertionError("rollback do diff corrompeu o _internal")
            if (rollback_diff_target / "_internal/diff-test-novo.txt").exists():
                raise AssertionError("rollback do diff não removeu o arquivo novo aplicado")
            if "Rollback concluído" not in bad_diff_log.read_text(encoding="utf-8", errors="replace"):
                raise AssertionError("o log não confirma rollback do diff")
            return ["rollback do diff restaurou a versão anterior"]

        def _scenario_sync() -> list[str]:
            sync_target = workspace / "sync-target"
            _copy_tree_fast(base, sync_target)
            historico_path = sync_target / "prompts" / "historico_system.txt"
            original_historico = historico_path.read_bytes()
            # Quebra o hard link antes de gravar para nunca mutar base/.
            historico_path.unlink()
            historico_path.write_text("prompt antigo de uma versao velha", encoding="utf-8")
            (sync_target / "_internal" / "orfao-teste.txt").write_text("orfao", encoding="utf-8")
            sync_staged = workspace / "sync-staged"
            staged_file = sync_staged / "prompts" / "historico_system.txt"
            staged_file.parent.mkdir(parents=True)
            staged_file.write_bytes(original_historico)
            removals_file = workspace / "sync-removals.txt"
            removals_file.write_text("_internal/orfao-teste.txt\n", encoding="utf-8")
            sync_log = workspace / "sync.log"
            try:
                sync_code = _run_helper(
                    updater,
                    package_zip,
                    sync_target,
                    sync_log,
                    sync=True,
                    staged=sync_staged,
                    removals=removals_file,
                    timeout=timeout,
                )
            finally:
                _stop_sig_processes(sync_target)
            if sync_code != 0:
                raise AssertionError(
                    f"sync retornou {sync_code}; log={sync_log}\n{_log_tail(sync_log)}"
                )
            if (sync_target / "prompts" / "historico_system.txt").read_bytes() != original_historico:
                raise AssertionError("sync não restaurou o arquivo canônico")
            if (sync_target / "_internal" / "orfao-teste.txt").exists():
                raise AssertionError("sync não removeu o órfão listado")
            if not (sync_target / "_internal" / "python311.dll").is_file():
                raise AssertionError("sync corrompeu arquivos intactos da instalação")
            if "Atualização aplicada e validada." not in sync_log.read_text(encoding="utf-8", errors="replace"):
                raise AssertionError("o log do sync não contém a validação final")
            return ["sync por arquivo restaurou o canônico, removeu órfãos e preservou os intactos"]

        def _scenario_sync_rollback() -> list[str]:
            sync_rollback_target = workspace / "sync-rollback-target"
            _copy_tree_fast(base, sync_rollback_target)
            (sync_rollback_target / "_internal" / "orfao-rollback.txt").write_text("orfao", encoding="utf-8")
            bad_sync_staged = workspace / "sync-bad-staged"
            bad_sig = bad_sync_staged / "sig.exe"
            bad_sig.parent.mkdir(parents=True)
            bad_sig.write_bytes(b"not-a-windows-executable")
            bad_removals_file = workspace / "sync-bad-removals.txt"
            bad_removals_file.write_text("_internal/orfao-rollback.txt\n", encoding="utf-8")
            bad_sync_log = workspace / "sync-bad.log"
            try:
                bad_sync_code = _run_helper(
                    updater,
                    package_zip,
                    sync_rollback_target,
                    bad_sync_log,
                    sync=True,
                    staged=bad_sync_staged,
                    removals=bad_removals_file,
                    timeout=timeout,
                )
            finally:
                _stop_sig_processes(sync_rollback_target)
            if bad_sync_code == 0:
                raise AssertionError("sync com executável inválido foi aceito")
            if (sync_rollback_target / "_internal" / "orfao-rollback.txt").read_bytes() != b"orfao":
                raise AssertionError("rollback do sync não restaurou o órfão removido")
            if not (sync_rollback_target / "_internal" / "python311.dll").is_file():
                raise AssertionError("rollback do sync corrompeu o _internal")
            return ["rollback do sync restaurou a instalação anterior sem corromper o _internal"]

        # Valida primeiro as rejeições com seu prazo original de 30 s. Não
        # disputar o volume temporário com extrações e rollbacks de pacotes
        # completos durante a inicialização do helper onefile.
        scenarios = (
            _scenario_rejections_and_active,
            _scenario_success,
            _scenario_rollback,
            _scenario_diff,
            _scenario_rollback_diff,
            _scenario_sync,
            _scenario_sync_rollback,
        )
        messages: list[str] = []
        for scenario in scenarios:
            messages.extend(scenario())
        return messages
    finally:
        for name in (
            "success-target",
            "rollback-target",
            "diff-target",
            "rollback-diff-target",
            "sync-target",
            "sync-rollback-target",
        ):
            _stop_sig_processes(workspace / name)
        shutil.rmtree(workspace, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--updater", type=Path, required=True)
    parser.add_argument("--package-zip", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--visible", action="store_true", help="executar na área de trabalho visível")
    args = parser.parse_args()
    if not args.visible:
        scripts_dir = str((ROOT / "scripts").resolve())
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        # Sem fallback: se o isolamento nao puder ser importado/usado, a
        # execucao e recusada em vez de lancar sig.exe na tela do usuario.
        from hidden_desktop import maybe_reexec_in_hidden_desktop

        rc = maybe_reexec_in_hidden_desktop(visible=False)
        if rc is not None:
            return rc
    try:
        for message in run(args.updater.resolve(), args.package_zip.resolve(), args.timeout):
            print(f"PASS: {message}")
        return 0
    except Exception as exc:
        print(f"FAIL: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
