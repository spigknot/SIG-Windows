"""Guarda de importacao para o discovery top-level do unittest.

Com `python -m unittest discover -s tests` (sem `-t .`) os modulos de teste
sao importados como top-level e `tests/__init__.py` nao roda. O loader do
unittest processa os arquivos em ordem alfabetica, entao este modulo (o
primeiro) dispara o mesmo guarda de desktop oculto na importacao, antes que
qualquer outro modulo de teste crie janelas. Sob pytest o guarda equivalente
vive em `tests/conftest.py:pytest_configure`; importado como pacote
(`tests.test_...`), vive em `tests/__init__.py`.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from pathlib import Path


def _carregar_hidden_desktop():
    caminho = Path(__file__).resolve().parents[1] / "scripts" / "hidden_desktop.py"
    spec = importlib.util.spec_from_file_location("_sig_hidden_desktop_guard00", caminho)
    if spec is None or spec.loader is None:  # pragma: no cover - arquivo do repo
        raise RuntimeError(f"hidden_desktop nao encontrado em {caminho}")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


hidden_desktop = _carregar_hidden_desktop()

_rc = hidden_desktop.ensure_hidden_desktop_for_tests()
if _rc is not None:
    # os._exit (nao SystemExit): o loader de discovery captura SystemExit na
    # importacao (_FailedTest) e continuaria importando neste processo visivel.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_rc)


@unittest.skipUnless(os.name == "nt", "desktop Win32 so existe no Windows")
class HiddenDesktopGuardTest(unittest.TestCase):
    def test_runner_real_esta_fora_do_desktop_interativo(self):
        if hidden_desktop.visible_requested():
            self.skipTest("visivel deliberado (SIG_TESTS_VISIBLE=1 ou --visible)")
        if not (
            hidden_desktop.looks_like_test_runner()
            or os.environ.get(hidden_desktop.FORCE_HIDDEN_ENV) == "1"
        ):
            self.skipTest("import comum, sem runner de testes")
        self.assertTrue(
            hidden_desktop.is_in_hidden_desktop(None),
            "runner de testes deveria estar no desktop oculto SigGates",
        )
        self.assertEqual(os.environ.get(hidden_desktop.REEXEC_ENV),
                         hidden_desktop.DEFAULT_DESKTOP_NAME)
