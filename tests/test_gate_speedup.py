"""Testes das melhorias de velocidade e isolamento dos gates de release."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SRC = ROOT / "src"
for _p in (str(SCRIPTS), str(SRC), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import hidden_desktop  # noqa: E402
import release  # noqa: E402
from updater_v2 import harness  # noqa: E402


class HiddenDesktopTests(unittest.TestCase):
    def test_maybe_reexec_returns_none_when_visible(self):
        # patch.dict: a propagacao deliberada do visivel nao pode vazar
        # SIG_TESTS_VISIBLE para os testes seguintes do mesmo processo.
        with patch.dict(os.environ):
            self.assertIsNone(hidden_desktop.maybe_reexec_in_hidden_desktop(visible=True))

    def test_env_alone_nao_comprova_desktop_oculto(self):
        # A variavel herdada/forjada nao basta: so o desktop real conta.
        with patch.dict(os.environ, {hidden_desktop.HIDDEN_DESKTOP_ENV: "1"}), \
             patch.object(hidden_desktop, "current_desktop_name", return_value="Default"):
            self.assertFalse(hidden_desktop.is_in_hidden_desktop())
            self.assertFalse(hidden_desktop.is_in_hidden_desktop(None))

    def test_maybe_reexec_none_quando_desktop_real_e_sig_gates(self):
        with patch.dict(os.environ), \
             patch.object(hidden_desktop, "current_desktop_name", return_value="SigGates"), \
             patch.object(hidden_desktop, "run_in_hidden_desktop",
                          side_effect=AssertionError("nao deveria relancar")):
            os.environ.pop(hidden_desktop.VISIBLE_ENV, None)
            os.environ.pop(hidden_desktop.REEXEC_ENV, None)
            self.assertIsNone(hidden_desktop.maybe_reexec_in_hidden_desktop())

    def test_maybe_reexec_falha_fechada_apos_reexec_no_default(self):
        with patch.dict(os.environ, {hidden_desktop.REEXEC_ENV: "SigGates"}), \
             patch.object(hidden_desktop, "current_desktop_name", return_value="Default"), \
             patch.object(hidden_desktop, "run_in_hidden_desktop") as run:
            os.environ.pop(hidden_desktop.VISIBLE_ENV, None)
            with self.assertRaises(RuntimeError):
                hidden_desktop.maybe_reexec_in_hidden_desktop()
            run.assert_not_called()

    def test_maybe_reexec_relanca_do_desktop_padrao(self):
        fake = subprocess.CompletedProcess(args=[], returncode=7, stdout=None, stderr=None)
        with patch.dict(os.environ), \
             patch.object(hidden_desktop, "current_desktop_name", return_value="Default"), \
             patch.object(hidden_desktop, "run_in_hidden_desktop", return_value=fake) as run:
            os.environ.pop(hidden_desktop.VISIBLE_ENV, None)
            os.environ.pop(hidden_desktop.REEXEC_ENV, None)
            self.assertEqual(hidden_desktop.maybe_reexec_in_hidden_desktop(), 7)
            run.assert_called_once()

    def test_maybe_reexec_replay_m_unittest_argv0_sujo_do_powershell(self):
        # Sob PowerShell, `python -m unittest` chega com argv0 literal
        # 'python.exe -m unittest': o replay precisa reconstruir `-m unittest`.
        fake = subprocess.CompletedProcess(args=[], returncode=0, stdout=None, stderr=None)
        with patch.dict(os.environ), \
             patch.object(hidden_desktop, "current_desktop_name", return_value="Default"), \
             patch.object(hidden_desktop, "run_in_hidden_desktop", return_value=fake) as run:
            os.environ.pop(hidden_desktop.VISIBLE_ENV, None)
            os.environ.pop(hidden_desktop.REEXEC_ENV, None)
            rc = hidden_desktop.maybe_reexec_in_hidden_desktop(
                ["python.exe -m unittest", "tests.test_x", "-v"])
            self.assertEqual(rc, 0)
            comando = run.call_args.args[0]
            self.assertEqual(comando, [sys.executable, "-m", "unittest", "tests.test_x", "-v"])

    def test_maybe_reexec_visivel_por_ambiente(self):
        with patch.dict(os.environ, {hidden_desktop.VISIBLE_ENV: "1"}), \
             patch.object(hidden_desktop, "run_in_hidden_desktop",
                          side_effect=AssertionError("nao deveria relancar")):
            self.assertIsNone(hidden_desktop.maybe_reexec_in_hidden_desktop())

    def test_looks_like_test_runner(self):
        casos = [
            (r"C:\Python311\Lib\unittest\__main__.py", "unittest", True),
            (r"C:\Python311\Lib\pytest\__main__.py", "pytest", True),
            ("app.py", r"C:\venv\Scripts\pytest.exe", True),
            (r"C:\Python311\Lib\multiprocessing\spawn.py", "spawn", False),
            ("meu_script.py", "meu_script.py", False),
        ]
        for main_file, argv0, esperado in casos:
            with self.subTest(main_file=main_file, argv0=argv0):
                self.assertEqual(
                    hidden_desktop.looks_like_test_runner(main_file, argv0), esperado)

    def test_ensure_tests_sem_runner_nao_relanca(self):
        with patch.dict(os.environ), \
             patch.object(hidden_desktop, "looks_like_test_runner", return_value=False), \
             patch.object(hidden_desktop, "maybe_reexec_in_hidden_desktop",
                          side_effect=AssertionError("nao deveria relancar")):
            os.environ.pop(hidden_desktop.VISIBLE_ENV, None)
            os.environ.pop(hidden_desktop.FORCE_HIDDEN_ENV, None)
            self.assertIsNone(hidden_desktop.ensure_hidden_desktop_for_tests())

    def test_ensure_tests_com_runner_relanca(self):
        with patch.dict(os.environ), \
             patch.object(hidden_desktop, "looks_like_test_runner", return_value=True), \
             patch.object(hidden_desktop, "_is_pytest_main", return_value=False), \
             patch.object(hidden_desktop, "maybe_reexec_in_hidden_desktop", return_value=3):
            os.environ.pop(hidden_desktop.VISIBLE_ENV, None)
            os.environ.pop(hidden_desktop.FORCE_HIDDEN_ENV, None)
            self.assertEqual(hidden_desktop.ensure_hidden_desktop_for_tests(), 3)

    def test_ensure_tests_pytest_adia_para_o_conftest(self):
        # Sob pytest, quem relanca e o pytest_configure do conftest (com
        # captura da saida); o guarda de importacao nao relanca aqui.
        with patch.dict(os.environ), \
             patch.object(hidden_desktop, "looks_like_test_runner", return_value=True), \
             patch.object(hidden_desktop, "_is_pytest_main", return_value=True), \
             patch.object(hidden_desktop, "maybe_reexec_in_hidden_desktop",
                          side_effect=AssertionError("nao deveria relancar")):
            os.environ.pop(hidden_desktop.VISIBLE_ENV, None)
            os.environ.pop(hidden_desktop.FORCE_HIDDEN_ENV, None)
            self.assertIsNone(hidden_desktop.ensure_hidden_desktop_for_tests())

    def test_conftest_pytest_registra_visible_e_sai_com_codigo_do_filho(self):
        import importlib
        import importlib.util
        from types import SimpleNamespace

        if importlib.util.find_spec("pytest") is None:
            self.skipTest("pytest nao instalado")
        conftest = importlib.import_module("tests.conftest")
        registradas = []

        class _Parser:
            def addoption(self, *args, **kwargs):
                registradas.append(args)

        conftest.pytest_addoption(_Parser())
        self.assertTrue(any("--visible" in args for args in registradas))

        fake_config = SimpleNamespace(
            option=SimpleNamespace(visible=False),
            pluginmanager=SimpleNamespace(getplugin=lambda _name: None),
        )
        completed = subprocess.CompletedProcess(
            args=[], returncode=5, stdout="saida-do-filho", stderr="")
        with patch.object(hidden_desktop, "reexec_in_hidden_desktop", return_value=completed), \
             redirect_stdout(io.StringIO()):
            with self.assertRaises(Exception) as ctx:
                conftest.pytest_configure(fake_config)
        self.assertEqual(getattr(ctx.exception, "returncode", None), 5)

    @unittest.skipUnless(os.name == "nt", "CreateDesktopW so existe no Windows")
    def test_run_in_hidden_desktop_uses_dedicated_desktop_and_env(self):
        code = (
            "import os, sys; "
            f"sys.path.insert(0, {str(SCRIPTS)!r}); "
            "import hidden_desktop; "
            "print(hidden_desktop.current_desktop_name()); "
            "print(hidden_desktop.is_in_hidden_desktop()); "
            "print(os.environ.get(hidden_desktop.HIDDEN_DESKTOP_ENV))"
        )
        completed = hidden_desktop.run_in_hidden_desktop(
            [sys.executable, "-c", code],
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        lines = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]
        self.assertEqual(lines, [hidden_desktop.DEFAULT_DESKTOP_NAME, "True", "1"])

    @unittest.skipUnless(os.name == "nt", "CreateDesktopW so existe no Windows")
    def test_run_in_hidden_desktop_enforces_timeout(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            hidden_desktop.run_in_hidden_desktop(
                [sys.executable, "-c", "import time; time.sleep(10)"],
                capture_output=True,
                timeout=0.5,
            )


class ParallelTestRunnerTests(unittest.TestCase):
    def test_parser_exposes_speedup_and_visibility_flags(self):
        p = release.parser()
        t = p.parse_args(["tests", "--quiet", "--serial", "--workers", "4", "--visible"])
        self.assertTrue(t.quiet)
        self.assertTrue(t.serial)
        self.assertEqual(t.workers, 4)
        self.assertTrue(t.visible)

        pf = p.parse_args(["preflight", "--quiet", "--skip-updater-harness", "--visible"])
        self.assertTrue(pf.skip_updater_harness)
        self.assertTrue(pf.visible)

        rel = p.parse_args(["release", "--version", "20261206_001", "--incremental", "--workers", "6", "--visible"])
        self.assertEqual(rel.workers, 6)
        self.assertTrue(rel.visible)

    def test_discover_test_modules_orders_heavy_modules_first(self):
        modules = release._discover_test_modules(ROOT)
        self.assertGreater(len(modules), 100)
        self.assertIn("updater_v2.test_updater", modules)
        self.assertIn("tests.test_gate_speedup", modules)
        heavy_present = [m for m in release.HEAVY_TEST_MODULES if m in modules]
        self.assertEqual(modules[: len(heavy_present)], heavy_present)

    def test_parallel_tests_command_pass_and_fail_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            (fake_root / "tests").mkdir()
            (fake_root / "tests" / "__init__.py").write_text("", encoding="utf-8")
            (fake_root / "tests" / "test_ok_one.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): self.assertEqual(1, 1)\n",
                encoding="utf-8",
            )
            (fake_root / "tests" / "test_ok_two.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_b(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with patch.object(release, "repo_root", return_value=fake_root), redirect_stdout(buf):
                rc = release.tests_command(quiet=True, emit_summary=True, workers=2)
            self.assertEqual(rc, 0)
            self.assertIn("PASS: tests modules=2", buf.getvalue())

            (fake_root / "tests" / "test_bad.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_fail(self): self.fail('boom')\n",
                encoding="utf-8",
            )
            buf_fail = io.StringIO()
            with patch.object(release, "repo_root", return_value=fake_root), redirect_stdout(buf_fail):
                rc_fail = release.tests_command(quiet=True, emit_summary=True, workers=2)
            self.assertEqual(rc_fail, 1)
            self.assertIn("FAIL: tests", buf_fail.getvalue())
            log_file = fake_root / "build" / "tests-failures.log"
            self.assertTrue(log_file.is_file())
            self.assertIn("boom", log_file.read_text(encoding="utf-8"))


class HarnessOptimizationTests(unittest.TestCase):
    def test_copy_tree_fast_preserves_source_when_unlinked_before_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "base"
            dst = Path(tmp) / "target"
            (src / "prompts").mkdir(parents=True)
            src_file = src / "prompts" / "a.txt"
            src_file.write_text("original", encoding="utf-8")

            harness._copy_tree_fast(src, dst)
            dst_file = dst / "prompts" / "a.txt"
            self.assertEqual(dst_file.read_text(encoding="utf-8"), "original")
            if os.name == "nt":
                self.assertEqual(src_file.stat().st_ino, dst_file.stat().st_ino)
            dst_file.unlink()
            dst_file.write_text("mutated", encoding="utf-8")
            self.assertEqual(src_file.read_text(encoding="utf-8"), "original")

    def test_zip_directory_uses_stored_and_supports_replace(self):
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            (src / "sig.exe").write_bytes(b"real-exe")
            (src / "keep.txt").write_bytes(b"keep")
            out = Path(tmp) / "out.zip"
            harness._zip_directory(src, out, extras={"extra.txt": b"hi"}, replace={"sig.exe": b"fake"})
            with zipfile.ZipFile(out) as zf:
                self.assertEqual(zf.read("sig.exe"), b"fake")
                self.assertEqual(zf.read("keep.txt"), b"keep")
                self.assertEqual(zf.read("extra.txt"), b"hi")
                for info in zf.infolist():
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED)


if __name__ == "__main__":
    unittest.main()
