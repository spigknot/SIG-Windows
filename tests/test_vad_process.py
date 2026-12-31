"""O worker do VAD não pode sobreviver ao fechamento do job nem à morte do pai."""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src import vad_process

ROOT = Path(__file__).resolve().parents[1]
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102


def _running_python():
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _kernel32():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    api.OpenProcess.restype = ctypes.c_void_p
    api.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    api.WaitForSingleObject.restype = ctypes.c_uint32
    api.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    api.TerminateProcess.restype = ctypes.c_int
    api.CloseHandle.argtypes = [ctypes.c_void_p]
    api.CloseHandle.restype = ctypes.c_int
    return api


class NoopTests(unittest.TestCase):
    def test_double_sem_handle_retorna_objeto_close_idempotente(self):
        fake = SimpleNamespace(pid=4242)
        job = vad_process.bind_worker(fake)
        self.assertEqual({"pid": 4242}, fake.__dict__)
        self.assertIsNone(job.close())
        self.assertIsNone(job.close())
        self.assertEqual({"pid": 4242}, fake.__dict__)

    def test_fora_do_windows_nao_inspeciona_handle_nem_chama_win32(self):
        fake = SimpleNamespace(pid=4242, _handle=123)
        context = patch.object(vad_process.os, "name", "posix") if os.name == "nt" else nullcontext()
        with context:
            job = vad_process.bind_worker(fake)
            self.assertIsNone(job.close())
        self.assertIsNone(job.close())
        self.assertEqual({"pid": 4242, "_handle": 123}, fake.__dict__)


@unittest.skipUnless(os.name == "nt", "Job Objects existem apenas no Windows")
class VadProcessTests(unittest.TestCase):
    def test_close_do_job_encerra_o_worker_e_repetir_close_e_inocuo(self):
        worker = _running_python()
        job = None
        try:
            job = vad_process.bind_worker(worker)
            self.assertIsNone(worker.poll())
            job.close()
            code = worker.wait(timeout=8)
            self.assertIsInstance(code, int)
            job.close()
            self.assertEqual(code, worker.returncode)
        finally:
            if job is not None:
                try:
                    job.close()
                except OSError:
                    pass
            if worker.poll() is None:
                worker.kill()
            worker.wait(timeout=8)

    def test_close_de_um_job_nao_encerra_outro_worker_nem_o_nao_vinculado(self):
        bystander = first = second = None
        jobs = []
        try:
            bystander = _running_python()
            first = _running_python()
            second = _running_python()
            jobs.append(vad_process.bind_worker(first))
            jobs.append(vad_process.bind_worker(second))
            jobs[0].close()
            first.wait(timeout=8)
            self.assertIsNone(second.poll())
            self.assertIsNone(bystander.poll())
            jobs[1].close()
            second.wait(timeout=8)
            self.assertIsNone(bystander.poll())
        finally:
            for job in reversed(jobs):
                try:
                    job.close()
                except OSError:
                    pass
            for process in (bystander, first, second):
                if process is not None and process.poll() is None:
                    process.kill()
                if process is not None:
                    process.wait(timeout=8)

    def test_morte_real_do_pai_encerra_o_worker_sem_orfao(self):
        parent_code = """
import subprocess
import sys
import time
from pathlib import Path
from src.vad_process import bind_worker

ready = Path(sys.argv[1])
worker = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(120)"],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
job = bind_worker(worker)
ready.write_text(str(worker.pid), encoding="ascii")
while True:
    time.sleep(1)
"""
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        api = _kernel32()
        worker_handle = None
        with tempfile.TemporaryDirectory(prefix="vad-job-test-") as directory:
            ready = Path(directory) / "ready.txt"
            parent = subprocess.Popen(
                [sys.executable, "-c", parent_code, str(ready)],
                cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            )
            try:
                deadline = time.monotonic() + 10
                pid = None
                while pid is None:
                    if ready.exists():
                        try:
                            content = ready.read_text(encoding="ascii").strip()
                        except OSError:
                            content = ""
                        if content:
                            pid = int(content)
                            break
                    if parent.poll() is not None:
                        self.fail(f"pai terminou antes de vincular o worker: {parent.stderr.read()}")
                    if time.monotonic() >= deadline:
                        self.fail("o pai não confirmou o vínculo do worker em 10 s")
                    time.sleep(0.05)
                # O handle mantido pelo teste impede reutilização desse PID enquanto esperamos.
                worker_handle = api.OpenProcess(0x00100000 | 0x0001, False, pid)
                if not worker_handle:
                    raise ctypes.WinError(ctypes.get_last_error())
                self.assertEqual(WAIT_TIMEOUT, api.WaitForSingleObject(worker_handle, 0))
                parent.kill()
                parent.wait(timeout=10)
                self.assertIsNotNone(parent.returncode)
                self.assertEqual(WAIT_OBJECT_0, api.WaitForSingleObject(worker_handle, 5000))
            finally:
                if parent.poll() is None:
                    parent.kill()
                parent.wait(timeout=10)
                if worker_handle:
                    api.TerminateProcess(worker_handle, 1)
                    api.CloseHandle(worker_handle)
                if parent.stderr:
                    parent.stderr.close()

    def test_erro_de_protecao_levanta_e_preserva_worker_em_outro_job(self):
        bystander = _running_python()
        job = None
        try:
            job = vad_process.bind_worker(bystander)
            for invalid in (SimpleNamespace(_handle=None), SimpleNamespace(_handle=0),
                            SimpleNamespace(_handle="inválido")):
                with self.subTest(handle=repr(invalid)):
                    with self.assertRaises(OSError):
                        vad_process.bind_worker(invalid)
                    self.assertIsNone(bystander.poll())
        finally:
            if job is not None:
                try:
                    job.close()
                except OSError:
                    pass
            if bystander.poll() is None:
                bystander.kill()
            bystander.wait(timeout=8)


if __name__ == "__main__":
    unittest.main()
