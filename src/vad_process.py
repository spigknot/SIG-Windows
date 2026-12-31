"""Contenção do processo worker do VAD em um Job Object Win32 exclusivo."""

from __future__ import annotations

import ctypes
import os

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


class _NoopJob:
    __slots__ = ()

    def close(self) -> None:
        pass


if os.name == "nt":
    from ctypes import wintypes

    class _IOCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInformation),
            ("IoInfo", _IOCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32_api = None

    def _kernel32():
        global _kernel32_api
        if _kernel32_api is None:
            api = ctypes.WinDLL("kernel32", use_last_error=True)
            api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            api.CreateJobObjectW.restype = wintypes.HANDLE
            api.SetInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ]
            api.SetInformationJobObject.restype = wintypes.BOOL
            api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            api.AssignProcessToJobObject.restype = wintypes.BOOL
            api.CloseHandle.argtypes = [wintypes.HANDLE]
            api.CloseHandle.restype = wintypes.BOOL
            _kernel32_api = api
        return _kernel32_api

    def _win32_error(context: str, code: int | None = None) -> OSError:
        error = ctypes.WinError(ctypes.get_last_error() if code is None else code)
        error.add_note(context)
        return error

    def _process_handle(process):
        """Handle nulo em double sem _handle é no-op; um _handle inválido reprova."""
        try:
            raw = process._handle
        except AttributeError:
            return None
        try:
            if raw is None or isinstance(raw, bool):
                raise ValueError("handle ausente")
            value = int(raw)
            if value == 0:
                raise ValueError("handle nulo")
            return wintypes.HANDLE(value)
        except (TypeError, ValueError, OverflowError) as error:
            raise OSError("worker sem handle de processo válido para o Job Object") from error

    class _WindowsJob:
        __slots__ = ("_handle", "_api")

        def __init__(self, api, handle):
            self._handle = handle
            self._api = api

        def close(self) -> None:
            handle = self._handle
            if handle is None:
                return
            self._handle = None
            if not self._api.CloseHandle(handle):
                raise _win32_error("não foi possível fechar o Job Object do worker")


def bind_worker(process):
    """Atribui ``process`` (Popen) a um Job Object próprio, com KILL_ON_JOB_CLOSE.

    O chamador deve manter o objeto devolvido até encerrar o worker. ``close()``
    encerra o job e é idempotente. Em Windows, uma falha de proteção levanta
    OSError sem encerrar o processo; o pai deve fazer o cleanup. Em outros
    sistemas ou para doubles sem ``_handle``, devolve um objeto close() inócuo.
    """
    if os.name != "nt":
        return _NoopJob()
    api = _kernel32()
    process_handle = _process_handle(process)
    if process_handle is None:
        return _NoopJob()

    job = api.CreateJobObjectW(None, None)
    if not job:
        raise _win32_error("não foi possível criar o Job Object do worker")
    information = _ExtendedLimitInformation()
    information.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not api.SetInformationJobObject(
        job,
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.addressof(information),
        ctypes.sizeof(information),
    ):
        code = ctypes.get_last_error()
        api.CloseHandle(job)
        raise _win32_error("não foi possível ativar KILL_ON_JOB_CLOSE", code)
    if not api.AssignProcessToJobObject(job, process_handle):
        code = ctypes.get_last_error()
        api.CloseHandle(job)
        raise _win32_error("não foi possível atribuir o worker ao Job Object", code)
    return _WindowsJob(api, job)
