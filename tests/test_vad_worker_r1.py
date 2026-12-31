"""Contrato do worker VAD para execução congelada, protocolo e escrita atômica."""
from __future__ import annotations

import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import vad_worker  # noqa: E402


def _write_pcm(path: Path, pcm: bytes, *, rate: int = 16000) -> None:
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(rate)
        target.writeframes(pcm)


def _read_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as source:
        return source.readframes(source.getnframes())


class R1StdioTests(unittest.TestCase):
    def test_windowed_reabre_os_tres_handles_herdados_com_utf8(self):
        if os.name != "nt":
            self.skipTest("handles herdados do Windows")
        code = (
            "import sys, json; sys.path.insert(0, sys.argv[1]); import vad_worker; "
            "sys.stdin = sys.stdout = sys.stderr = None; "
            "vad_worker._configure_stdio(); "
            "data = sys.stdin.read(); "
            "sys.stdout.write(json.dumps({'recebido': data, 'texto': 'ação'}, ensure_ascii=False)); "
            "sys.stdout.flush(); "
            "sys.stderr.write('aviso ção\\n'); sys.stderr.flush()"
        )
        payload = '{"vad_type":"webrtc","observação":"coração"}'
        env = dict(os.environ, PYTHONIOENCODING="cp1252")
        completed = subprocess.run(
            [sys.executable, "-c", code, str(ROOT / "src")],
            input=payload.encode("utf-8"),
            capture_output=True,
            timeout=60,
            env=env,
        )
        self.assertEqual(0, completed.returncode, completed.stderr.decode("utf-8", "replace"))
        self.assertEqual(payload, json.loads(completed.stdout.decode("utf-8"))["recebido"])
        self.assertIn("ação", completed.stdout.decode("utf-8"))
        self.assertEqual("aviso ção", completed.stderr.decode("utf-8").strip())

    def test_sem_stdin_herdado_reprova_emitindo_stderr_sem_janela(self):
        fake = {}

        def reopen(name):
            if name == "stdin":
                raise RuntimeError("worker VAD sem stdin herdado (GetStdHandle falhou)")
            stream = io.StringIO()
            fake[name] = stream
            return stream

        with mock.patch.object(vad_worker.sys, "stdin", None), mock.patch.object(
            vad_worker.sys, "stdout", None
        ), mock.patch.object(vad_worker.sys, "stderr", None), mock.patch.object(
            vad_worker, "_reopen_standard_stream", side_effect=reopen
        ):
            self.assertEqual(1, vad_worker.main())
        self.assertIn("stdin herdado", fake["stderr"].getvalue())
        self.assertEqual("", fake["stdout"].getvalue())


class R1DepsTests(unittest.TestCase):
    def test_frozen_resolve_vad_deps_ao_lado_de_sys_executable(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            with mock.patch.object(vad_worker.sys, "frozen", True, create=True), mock.patch.object(
                vad_worker.sys, "executable", str(base / "sig.exe")
            ):
                self.assertEqual(base / "vad_deps", vad_worker._vad_deps_path(str(base / "ignorado")))

    def test_nao_frozen_usa_pasta_recebida_e_rejeita_ausente(self):
        self.assertEqual(Path("relativa/vad_deps"), vad_worker._vad_deps_path("relativa/vad_deps"))
        with self.assertRaisesRegex(RuntimeError, "vad_deps"):
            vad_worker._vad_deps_path(None)

    def test_dlls_ficam_registradas_e_pasta_vem_primeiro_no_sys_path(self):
        with tempfile.TemporaryDirectory() as folder:
            deps = Path(folder) / "vad_deps"
            (deps / "numpy.libs").mkdir(parents=True)
            (deps / "onnxruntime" / "capi").mkdir(parents=True)
            seen = []
            handles = []

            def add(path):
                seen.append(path)
                handle = object()
                handles.append(handle)
                return handle

            previous = list(sys.path)
            with mock.patch.object(vad_worker.os, "name", "nt"), mock.patch.object(
                vad_worker.os, "add_dll_directory", add
            ), mock.patch.object(vad_worker, "_DLL_DIRECTORY_HANDLES", []), mock.patch.object(
                vad_worker, "_ACTIVE_DEPS", None
            ):
                vad_worker._configure_dependencies(str(deps))
                self.assertEqual([str(deps), str(deps / "numpy.libs"), str(deps / "onnxruntime" / "capi")], seen)
                self.assertEqual(handles, vad_worker._DLL_DIRECTORY_HANDLES)
                self.assertEqual(str(deps), sys.path[0])
                self.assertEqual(deps, vad_worker._ACTIVE_DEPS)
            sys.path[:] = previous


class R1AudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_escreve_audio_original_byte_a_byte_e_um_replace(self):
        pcm = struct.pack("<12h", *range(-6, 6))
        output = self.root / "saída.wav"
        calls = []
        real_replace = os.replace

        def replace(source, destination):
            calls.append((Path(source), Path(destination)))
            real_replace(source, destination)

        with mock.patch.object(vad_worker.os, "replace", side_effect=replace):
            vad_worker._write_filtered_wav(output, pcm, [(1, 3), (5, 7)], 16000)
        self.assertEqual(1, len(calls))
        self.assertEqual(output, calls[0][1])
        self.assertNotEqual(output, calls[0][0])
        self.assertFalse(calls[0][0].exists())
        self.assertEqual([output], list(self.root.iterdir()))
        self.assertEqual(pcm[2:6] + pcm[10:14], _read_pcm(output))

    def test_falha_de_escrita_limpa_provisorio_e_preserva_destino_anterior(self):
        pcm = struct.pack("<8h", *range(8))
        output = self.root / "saída.wav"
        output.write_bytes(b"resultado anterior")
        real_open = wave.open

        class BrokenWave:
            def __init__(self, path, mode):
                self.inner = real_open(path, mode)

            def __enter__(self):
                self.inner.__enter__()
                return self

            def __exit__(self, *exc):
                return self.inner.__exit__(*exc)

            def setnchannels(self, value):
                return self.inner.setnchannels(value)

            def setsampwidth(self, value):
                return self.inner.setsampwidth(value)

            def setframerate(self, value):
                return self.inner.setframerate(value)

            def writeframesraw(self, _data):
                raise RuntimeError("disco recusou a escrita")

        with mock.patch.object(vad_worker.wave, "open", side_effect=BrokenWave):
            with self.assertRaisesRegex(RuntimeError, "disco recusou"):
                vad_worker._write_filtered_wav(output, pcm, [(0, 2)], 16000)
        self.assertEqual(b"resultado anterior", output.read_bytes())
        self.assertEqual([output], list(self.root.iterdir()))

    def test_replace_que_falha_nao_apaga_destino_e_remove_temporario(self):
        pcm = struct.pack("<8h", *range(8))
        output = self.root / "saída.wav"
        output.write_bytes(b"resultado anterior")
        with mock.patch.object(vad_worker.os, "replace", side_effect=OSError("sem permissão")):
            with self.assertRaises(OSError):
                vad_worker._write_filtered_wav(output, pcm, [(0, 2)], 16000)
        self.assertEqual(b"resultado anterior", output.read_bytes())
        self.assertEqual([output], list(self.root.iterdir()))

    def test_process_file_nao_expoe_erro_vazio_nem_apaga_saida_anterior(self):
        source = self.root / "entrada.wav"
        _write_pcm(source, struct.pack("<8h", *range(8)))
        output = self.root / "saída.wav"
        output.write_bytes(b"resultado anterior")

        def detect(_pcm, _frames, _rate):
            raise RuntimeError("")

        result = vad_worker._process_file({"input": str(source), "output": str(output)}, detect)
        self.assertFalse(result["ok"])
        self.assertTrue(result["error"].strip())
        self.assertIn("RuntimeError", result["error"])
        self.assertEqual(b"resultado anterior", output.read_bytes())
        self.assertEqual({source, output}, set(self.root.iterdir()))

    def test_main_devolve_zero_e_preserva_protocolo_json_com_acentos(self):
        source = self.root / "entrada.wav"
        output = self.root / "saída.wav"
        pcm = struct.pack("<12h", *range(-6, 6))
        _write_pcm(source, pcm)
        request = {
            "vad_type": "webrtc",
            "level": "1",
            "vad_deps": str(self.root / "vad_deps"),
            "files": [{"input": str(source), "output": str(output)}],
        }
        stdin, stdout, stderr = io.StringIO(json.dumps(request, ensure_ascii=False)), io.StringIO(), io.StringIO()
        seen = {}
        with mock.patch.dict(os.environ, {"OPENBLAS_NUM_THREADS": "8"}), mock.patch.object(
            vad_worker.sys, "stdin", stdin
        ), mock.patch.object(vad_worker.sys, "stdout", stdout), mock.patch.object(
            vad_worker.sys, "stderr", stderr
        ), mock.patch.object(vad_worker, "_configure_dependencies", side_effect=lambda _p: seen.update(
            threads=os.environ.get("OPENBLAS_NUM_THREADS"), path=_p
        )), mock.patch.object(
            vad_worker, "_webrtc_detector", return_value=lambda _pcm, _frames, _rate: [(1, 3)]
        ):
            self.assertEqual(0, vad_worker.main())
        self.assertEqual("1", seen["threads"])
        self.assertEqual(request["vad_deps"], seen["path"])
        self.assertEqual("", stderr.getvalue())
        lines = stdout.getvalue().splitlines()
        self.assertEqual(1, len(lines))
        result = json.loads(lines[0])
        self.assertTrue(result["ok"])
        self.assertEqual(str(source), result["input"])
        self.assertEqual(str(output), result["output"])
        self.assertEqual(1, result["segment_count"])
        self.assertEqual(pcm[2:6], _read_pcm(output))
        self.assertEqual(1, len(list(self.root.glob("saída.wav"))))

    def test_openblas_e_forcado_antes_de_importar_numpy(self):
        seen = {}
        real_import = __import__

        def fake_import(name, *args, **kwargs):
            if name == "numpy":
                seen["threads"] = os.environ.get("OPENBLAS_NUM_THREADS")
                raise RuntimeError("parei antes de numpy")
            return real_import(name, *args, **kwargs)

        with mock.patch.dict(os.environ, {"OPENBLAS_NUM_THREADS": "8"}), mock.patch(
            "builtins.__import__", side_effect=fake_import
        ):
            with self.assertRaisesRegex(RuntimeError, "parei antes de numpy"):
                vad_worker._silero_detector("1")
        self.assertEqual("1", seen["threads"])


class R1FatalTests(unittest.TestCase):
    def _run_main(self, text, *, eof_error=False):
        stdin, stdout, stderr = io.StringIO(), io.StringIO(), io.StringIO()
        if eof_error:
            class EofInput(io.StringIO):
                def read(self, *args, **kwargs):
                    raise EOFError("")
            stdin = EofInput("ignorado")
        else:
            stdin = io.StringIO(text)
        with mock.patch.object(vad_worker.sys, "stdin", stdin), mock.patch.object(
            vad_worker.sys, "stdout", stdout
        ), mock.patch.object(vad_worker.sys, "stderr", stderr):
            result = vad_worker.main()
        return result, stdout.getvalue(), stderr.getvalue()

    def test_stdin_vazio_e_eof_reprovam_com_mensagem_util(self):
        for eof_error in (False, True):
            with self.subTest(eof_error=eof_error):
                result, stdout, stderr = self._run_main("   " if not eof_error else "", eof_error=eof_error)
                self.assertEqual(1, result)
                self.assertEqual("", stdout)
                self.assertIn("EOF", stderr)
                self.assertNotIn("Traceback", stderr)

    def test_erro_fatal_de_main_emite_stderr_e_devolve_1(self):
        result, stdout, stderr = self._run_main(
            json.dumps({"vad_type": "silero", "vad_deps": "pasta/que/não/existe"})
        )
        self.assertEqual(1, result)
        self.assertEqual("", stdout)
        self.assertIn("pasta de dependências não encontrada", stderr)
        self.assertIn("erro fatal", stderr)


if __name__ == "__main__":
    unittest.main()
