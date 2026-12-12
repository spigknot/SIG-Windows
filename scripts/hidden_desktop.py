"""Executa comandos em um desktop Windows dedicado e oculto (CreateDesktopW).

Toda a arvore de processos iniciada no desktop oculto herda esse desktop
(python, Tk, sig.exe, SigUpdater.exe, ffplay), impedindo que janelas de teste
ou gates aparecam sobre o trabalho do usuario ou roubem o foco.

Falha fechada: se o desktop oculto nao puder ser criado/usado no Windows, a
execucao e recusada em vez de cair para a area visivel. A unica forma de rodar
visivel e deliberada: `--visible` no gate/script ou `SIG_TESTS_VISIBLE=1`.
A presenca da variavel de ambiente, sozinha, nunca comprova o isolamento --
so o desktop real da thread (`GetThreadDesktop`) conta.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from ctypes import wintypes
from pathlib import Path

DEFAULT_DESKTOP_NAME = "SigGates"
HIDDEN_DESKTOP_ENV = "SIG_HIDDEN_DESKTOP"
REEXEC_ENV = "SIG_HIDDEN_DESKTOP_REEXEC"
VISIBLE_ENV = "SIG_TESTS_VISIBLE"
FORCE_HIDDEN_ENV = "SIG_TESTS_HIDDEN_DESKTOP"

_GENERIC_ALL = 0x10000000
_CREATE_NO_WINDOW = 0x08000000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_STARTF_USESTDHANDLES = 0x00000100
_INFINITE = 0xFFFFFFFF
_WAIT_TIMEOUT = 0x00000102
_HANDLE_FLAG_INHERIT = 0x00000001
_DUPLICATE_SAME_ACCESS = 0x00000002
_UOI_NAME = 2


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def current_desktop_name() -> str | None:
    """Retorna o nome do desktop Win32 da thread atual, ou None fora do Windows."""
    if os.name != "nt":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
        user32.GetThreadDesktop.restype = wintypes.HANDLE
        user32.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL
        desktop = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        if not desktop:
            return None
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD()
        ok = user32.GetUserObjectInformationW(
            desktop, _UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)
        )
        if not ok:
            return None
        return buf.value or None
    except Exception:
        return None


def is_in_hidden_desktop(desktop_name: str | None = DEFAULT_DESKTOP_NAME) -> bool:
    """True somente se o desktop REAL da thread e o desktop oculto esperado.

    A variavel `SIG_HIDDEN_DESKTOP` e apenas um marcador diagnostico: ela pode
    ser herdada/forjada e nao comprova isolamento. Com `desktop_name=None`,
    qualquer desktop que nao o interativo (`Default`) conta como oculto.
    """
    name = current_desktop_name()
    if not name:
        return False
    if desktop_name is None:
        return name.casefold() != "default"
    return name.casefold() == desktop_name.casefold()


def _on_non_user_desktop() -> bool:
    """True se a thread esta em qualquer desktop que nao o interativo padrao."""
    name = current_desktop_name()
    return bool(name and name.casefold() != "default")


def visible_requested(explicit: bool = False, argv=None) -> bool:
    """Visivel somente quando pedido deliberadamente (flag, argv ou ambiente)."""
    if explicit:
        return True
    if os.environ.get(VISIBLE_ENV) == "1":
        return True
    args = list(sys.argv if argv is None else argv)
    return "--visible" in args


def looks_like_test_runner(main_file: str | None = None, argv0: str | None = None) -> bool:
    """Detecta `python -m unittest`, `python -m pytest` e o console `pytest`.

    Usado pelos guardas de `tests/` para nao disparar reexecucao num import
    comum (IDE, script qualquer, outro modulo). Workers de multiprocessing
    (spawn) nunca sao tratados como runner: eles herdam o desktop do pai.
    """
    if main_file is None:
        main_file = getattr(sys.modules.get("__main__"), "__file__", "") or ""
    if argv0 is None:
        argv0 = sys.argv[0] if sys.argv else ""
    text = f"{main_file} {argv0}".replace("\\", "/").lower()
    if "multiprocessing" in text or "spawn" in text:
        return False
    parts = {part for part in text.replace(" ", "/").split("/") if part}
    if "unittest/__main__" in text or "pytest/__main__" in text:
        return True
    return any(
        part in {"pytest", "pytest.exe", "py.test", "py.test.exe"}
        or part.startswith("pytest-")
        for part in parts
    )


def _build_environment_block(env: Mapping[str, str]) -> ctypes.Array:
    entries = [f"{key}={value}" for key, value in env.items()]
    block = "\0".join(entries) + "\0\0"
    return ctypes.create_unicode_buffer(block)


def _duplicate_inheritable(kernel32, raw_handle: int) -> wintypes.HANDLE | None:
    if not raw_handle or raw_handle == -1:
        return None
    current_process = kernel32.GetCurrentProcess()
    duplicated = wintypes.HANDLE()
    ok = kernel32.DuplicateHandle(
        current_process,
        wintypes.HANDLE(raw_handle),
        current_process,
        ctypes.byref(duplicated),
        0,
        True,
        _DUPLICATE_SAME_ACCESS,
    )
    return duplicated if ok else None


def run_in_hidden_desktop(
    command: Sequence[str],
    *,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
    desktop_name: str = DEFAULT_DESKTOP_NAME,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Executa `command` em um desktop Win32 separado e invisivel."""
    cmd_list = [str(part) for part in command]
    child_env = dict(os.environ if env is None else env)
    child_env[HIDDEN_DESKTOP_ENV] = "1"
    # O filho nasce no desktop oculto: o marcador de visibilidade deliberada do
    # pai nao pode vazar para ele, e o marcador de reexecucao registra a
    # tentativa para o guarda falhar fechado se o filho nao estiver isolado.
    child_env.pop(VISIBLE_ENV, None)
    child_env[REEXEC_ENV] = desktop_name

    if os.name != "nt":
        return subprocess.run(
            cmd_list,
            cwd=str(cwd) if cwd is not None else None,
            env=child_env,
            timeout=timeout,
            capture_output=capture_output,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    import msvcrt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.CreateDesktopW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.restype = wintypes.BOOL

    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.DuplicateHandle.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.DuplicateHandle.restype = wintypes.BOOL
    kernel32.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
    kernel32.SetHandleInformation.restype = wintypes.BOOL
    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    desktop = user32.CreateDesktopW(desktop_name, None, None, 0, _GENERIC_ALL, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())

    stdout_tmp = None
    stderr_tmp = None
    dup_handles: list[wintypes.HANDLE] = []
    process_info = _PROCESS_INFORMATION()
    try:
        if capture_output:
            stdout_tmp = tempfile.TemporaryFile(mode="w+b")
            stderr_tmp = tempfile.TemporaryFile(mode="w+b")
            h_out = msvcrt.get_osfhandle(stdout_tmp.fileno())
            h_err = msvcrt.get_osfhandle(stderr_tmp.fileno())
            kernel32.SetHandleInformation(wintypes.HANDLE(h_out), _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT)
            kernel32.SetHandleInformation(wintypes.HANDLE(h_err), _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT)
            std_out = wintypes.HANDLE(h_out)
            std_err = wintypes.HANDLE(h_err)
        else:
            std_out = None
            std_err = None
            try:
                sys.stdout.flush()
                std_out = _duplicate_inheritable(kernel32, msvcrt.get_osfhandle(sys.stdout.fileno()))
                if std_out is not None:
                    dup_handles.append(std_out)
            except Exception:
                std_out = None
            try:
                sys.stderr.flush()
                std_err = _duplicate_inheritable(kernel32, msvcrt.get_osfhandle(sys.stderr.fileno()))
                if std_err is not None:
                    dup_handles.append(std_err)
            except Exception:
                std_err = None
            if std_out is None:
                stdout_tmp = tempfile.TemporaryFile(mode="w+b")
                h_out = msvcrt.get_osfhandle(stdout_tmp.fileno())
                kernel32.SetHandleInformation(wintypes.HANDLE(h_out), _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT)
                std_out = wintypes.HANDLE(h_out)
            if std_err is None:
                stderr_tmp = tempfile.TemporaryFile(mode="w+b")
                h_err = msvcrt.get_osfhandle(stderr_tmp.fileno())
                kernel32.SetHandleInformation(wintypes.HANDLE(h_err), _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT)
                std_err = wintypes.HANDLE(h_err)

        startup = _STARTUPINFOW()
        startup.cb = ctypes.sizeof(startup)
        startup.lpDesktop = f"WinSta0\\{desktop_name}"
        startup.dwFlags = _STARTF_USESTDHANDLES
        startup.hStdInput = None
        startup.hStdOutput = std_out
        startup.hStdError = std_err

        cmd_buffer = ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd_list))
        env_block = _build_environment_block(child_env)
        cwd_text = str(cwd) if cwd is not None else None
        flags = _CREATE_NO_WINDOW | _CREATE_UNICODE_ENVIRONMENT

        ok = kernel32.CreateProcessW(
            None,
            cmd_buffer,
            None,
            None,
            True,
            flags,
            ctypes.byref(env_block),
            cwd_text,
            ctypes.byref(startup),
            ctypes.byref(process_info),
        )
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

        wait_ms = _INFINITE if timeout is None else max(1, int(timeout * 1000))
        wait_rc = kernel32.WaitForSingleObject(process_info.hProcess, wait_ms)
        if wait_rc == _WAIT_TIMEOUT:
            kernel32.TerminateProcess(process_info.hProcess, 1)
            kernel32.WaitForSingleObject(process_info.hProcess, 5000)
            out_text = _read_temp_text(stdout_tmp)
            err_text = _read_temp_text(stderr_tmp)
            raise subprocess.TimeoutExpired(cmd_list, timeout or 0, output=out_text, stderr=err_text)

        exit_code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(process_info.hProcess, ctypes.byref(exit_code))

        out_text = _read_temp_text(stdout_tmp) if stdout_tmp is not None else ""
        err_text = _read_temp_text(stderr_tmp) if stderr_tmp is not None else ""
        if not capture_output:
            if stdout_tmp is not None and out_text:
                sys.stdout.write(out_text)
                sys.stdout.flush()
            if stderr_tmp is not None and err_text:
                sys.stderr.write(err_text)
                sys.stderr.flush()
        return subprocess.CompletedProcess(
            args=cmd_list,
            returncode=int(exit_code.value),
            stdout=out_text if capture_output else None,
            stderr=err_text if capture_output else None,
        )
    finally:
        if process_info.hProcess:
            kernel32.CloseHandle(process_info.hProcess)
        if process_info.hThread:
            kernel32.CloseHandle(process_info.hThread)
        for handle in dup_handles:
            kernel32.CloseHandle(handle)
        if stdout_tmp is not None:
            stdout_tmp.close()
        if stderr_tmp is not None:
            stderr_tmp.close()
        user32.CloseDesktop(desktop)


def _read_temp_text(handle) -> str:
    if handle is None:
        return ""
    handle.flush()
    handle.seek(0)
    return handle.read().decode("utf-8", errors="replace")


_REPLAY_M_RE = re.compile(r"(?:^|\s)-m\s+([A-Za-z_][\w.]*)")


def _replay_command(argv: Sequence[str]) -> list[str]:
    """Constroi o comando do filho a partir de `sys.argv` sem confiar no argv0.

    Sob `python -m unittest`/`-m pytest` lancados pelo PowerShell, o argv0
    chega como a string literal `'python.exe -m unittest'` (nao e um caminho):
    relancar `[exe, *sys.argv]` tentaria abrir esse arquivo. Reconstruimos a
    forma `-m modulo`. Para runners, o `__main__.__file__` real tambem serve.
    Scripts comuns mantem a forma `[exe, script, ...]` de sempre.
    """
    argv_list = [str(a) for a in argv]
    if not argv_list:
        return [sys.executable]
    rest = argv_list[1:]
    argv0 = argv_list[0]
    match = _REPLAY_M_RE.search(argv0)
    if match:
        return [sys.executable, "-m", match.group(1), *rest]
    main_file = getattr(sys.modules.get("__main__"), "__file__", "") or ""
    if main_file and os.path.isfile(main_file) and looks_like_test_runner(main_file, argv0):
        return [sys.executable, main_file, *rest]
    base = argv0.replace("\\", "/").rstrip("/").split("/")[-1].lower()
    if base in {"pytest", "pytest.exe", "py.test", "py.test.exe"}:
        return [sys.executable, "-m", "pytest", *rest]
    return [sys.executable, *argv_list]


def reexec_in_hidden_desktop(
    argv: Sequence[str] | None = None,
    *,
    visible: bool = False,
    desktop_name: str = DEFAULT_DESKTOP_NAME,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[str] | None:
    """Relanca o processo atual no desktop oculto; devolve o CompletedProcess.

    None quando a execucao deve continuar no processo atual (visivel
    deliberado, ja isolado em `desktop_name` ou em outro desktop nao
    interativo, ou nao-Windows).

    Falha fechada no Windows: se um reexec ja foi tentado (`REEXEC_ENV`) e o
    processo continua no desktop interativo, levanta `RuntimeError` em vez de
    seguir visivel ou entrar em loop de relancamentos. Importar este modulo
    nao tem efeito colateral: o relancamento so ocorre na chamada explicita.
    """
    argv_list = list(sys.argv if argv is None else argv)
    if visible_requested(visible, argv_list):
        # Propaga a escolha deliberada aos filhos (workers de teste inclusos):
        # sem isto, um worker nascido visivel tentaria se esconder sozinho.
        os.environ[VISIBLE_ENV] = "1"
        return None
    if os.name != "nt":
        return None
    name = current_desktop_name()
    if name and name.casefold() == desktop_name.casefold():
        return None
    if name and name.casefold() != "default":
        return None
    if os.environ.get(REEXEC_ENV):
        raise RuntimeError(
            "desktop oculto recusado: o reexec ja foi tentado, mas o processo "
            f"continua no desktop {name!r}. Recusando executar em area visivel; "
            "verifique se outro processo ja detem o desktop SigGates."
        )
    command = _replay_command(argv_list)
    return run_in_hidden_desktop(
        command,
        cwd=os.getcwd(),
        desktop_name=desktop_name,
        capture_output=capture_output,
    )


def maybe_reexec_in_hidden_desktop(
    argv: Sequence[str] | None = None,
    *,
    visible: bool = False,
    desktop_name: str = DEFAULT_DESKTOP_NAME,
) -> int | None:
    """Codigo de saida do filho relancado, ou None se nada foi relancado."""
    completed = reexec_in_hidden_desktop(
        argv, visible=visible, desktop_name=desktop_name, capture_output=False)
    return completed.returncode if completed is not None else None


def _is_pytest_main(argv0: str | None = None) -> bool:
    main_file = getattr(sys.modules.get("__main__"), "__file__", "") or ""
    text = f"{main_file} {argv0 or ''}".replace("\\", "/").lower()
    parts = {part for part in text.replace(" ", "/").split("/") if part}
    return (
        "pytest/__main__" in text
        or "-m pytest" in text
        or any(p in {"pytest", "pytest.exe", "py.test", "py.test.exe"}
               or p.startswith("pytest-") for p in parts)
    )


def ensure_hidden_desktop_for_tests(argv: Sequence[str] | None = None) -> int | None:
    """Guarda dos pontos de entrada de teste (unittest/pytest/discovery).

    So atua quando este processo e de fato um runner de testes
    (`looks_like_test_runner`) ou quando `SIG_TESTS_HIDDEN_DESKTOP=1` forca a
    protecao num runner customizado. Num import comum devolve None sem tocar
    em nada -- e essa a garantia que impede reexecucao ao importar `tests/`.
    Retorna o codigo do filho quando relanca; quem chama deve sair com ele.
    """
    argv_list = list(sys.argv if argv is None else argv)
    if visible_requested(False, argv_list):
        os.environ[VISIBLE_ENV] = "1"
        return None
    forced = os.environ.get(FORCE_HIDDEN_ENV) == "1"
    if not forced and not looks_like_test_runner(argv0=argv_list[0] if argv_list else None):
        return None
    if not forced and _is_pytest_main(argv_list[0] if argv_list else None):
        # Sob pytest quem relanca e o `tests/conftest.py:pytest_configure`,
        # com captura explicita da saida do filho. Relancar aqui (na
        # importacao do pacote, durante o carregamento dos conftest) herdaria
        # o stdout ja capturado pelo pytest e perderia o relatorio.
        return None
    return maybe_reexec_in_hidden_desktop(argv_list, visible=False)


def main() -> int:
    parser = argparse.ArgumentParser(description="Executa comando em desktop Windows oculto.")
    parser.add_argument("--desktop", default=DEFAULT_DESKTOP_NAME)
    parser.add_argument("--visible", action="store_true",
                        help="deliberado: executar na area de trabalho visivel (debug)")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        parser.error("informe o comando apos --")
    if args.visible:
        env = dict(os.environ)
        env[VISIBLE_ENV] = "1"
        return subprocess.run(cmd, env=env, check=False).returncode
    try:
        completed = run_in_hidden_desktop(cmd, desktop_name=args.desktop, capture_output=False)
    except Exception as exc:  # falha fechada: nunca roda visivel por engano
        print(f"FAIL: desktop oculto indisponivel ({exc}); comando nao executado.", file=sys.stderr)
        return 2
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
