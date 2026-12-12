"""Regression tests for the executable build and release gates.

Guarda de desktop oculto: importar este pacote num runner de testes
(`python -m unittest ...`, discovery com top-level na raiz, pytest) relanca o
processo inteiro no desktop dedicado `SigGates` antes que qualquer modulo de
teste crie janelas Tk. Num import comum (IDE, script, outro modulo) o guarda
devolve None sem efeito algum -- ver `ensure_hidden_desktop_for_tests` em
`scripts/hidden_desktop.py`. Visivel somente por pedido deliberado:
`SIG_TESTS_VISIBLE=1` (ou `--visible` no pytest/gates). Sem fallback: se o
desktop oculto nao puder ser usado, a execucao e recusada.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path


def _carregar_hidden_desktop():
    caminho = Path(__file__).resolve().parents[1] / "scripts" / "hidden_desktop.py"
    spec = importlib.util.spec_from_file_location("_sig_hidden_desktop_guard", caminho)
    if spec is None or spec.loader is None:  # pragma: no cover - arquivo do repo
        raise RuntimeError(f"hidden_desktop nao encontrado em {caminho}")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _garantir_desktop_oculto_para_testes() -> None:
    modulo = _carregar_hidden_desktop()
    rc = modulo.ensure_hidden_desktop_for_tests()
    if rc is not None:
        # O filho ja rodou no desktop oculto; sair com o codigo dele sem
        # continuar a importar modulos de teste neste processo visivel.
        # os._exit (nao SystemExit): o loader de discovery captura
        # SystemExit na importacao e seguiria importando visivel.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(rc)


_garantir_desktop_oculto_para_testes()
