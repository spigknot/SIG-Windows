"""Executa comandos em um desktop Windows dedicado e oculto (CreateDesktopW).

Toda a arvore de processos iniciada no desktop oculto herda esse desktop
(python, Tk, sig.exe, SigUpdater.exe, ffplay), impedindo que janelas de teste
ou gates aparecam sobre o trabalho do usuario ou roubem o foco.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from ctypes import wintypes
from pathlib import Path

DEFAULT_DESKTOP_NAME = "SigGates"
HIDDEN_DESKTOP_ENV = "SIG_HIDDEN_DESKTOP"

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


def is_in_hidden_desktop() -> bool:
    """Indica se o processo atual ja executa em um desktop oculto."""
    if os.environ.get(HIDDEN_DESKTOP_ENV) == "1":
        return True
    name = current_desktop_name()
    return bool(name and name.casefold() != "default")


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


def maybe_reexec_in_hidden_desktop(
    argv: Sequence[str] | None = None,
    *,
    visible: bool = False,
    desktop_name: str = DEFAULT_DESKTOP_NAME,
) -> int | None:
    """Relanca o script atual no desktop oculto quando aplicavel.

    Retorna o codigo de saida do processo filho se relancou, ou None quando a
    execucao deve continuar no processo atual (ja oculto, `--visible`, ou nao-Windows).
    """
    if visible or os.name != "nt" or is_in_hidden_desktop():
        return None
    command = [sys.executable, *(sys.argv if argv is None else argv)]
    completed = run_in_hidden_desktop(
        command,
        cwd=os.getcwd(),
        desktop_name=desktop_name,
        capture_output=False,
    )
    return completed.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="Executa comando em desktop Windows oculto.")
    parser.add_argument("--desktop", default=DEFAULT_DESKTOP_NAME)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        parser.error("informe o comando apos --")
    completed = run_in_hidden_desktop(cmd, desktop_name=args.desktop, capture_output=False)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
