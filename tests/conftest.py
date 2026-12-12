"""Isolamento de estado e de desktop entre os testes da suíte do SIG.

Duas proteções independentes:

1. Desktop oculto (Windows): o `pytest_configure` relança o processo no
   desktop dedicado `SigGates` (`scripts/hidden_desktop.py`) antes da coleta,
   para nenhum teste abrir janela sobre o trabalho do usuário. Visível só por
   pedido deliberado: `--visible` ou `SIG_TESTS_VISIBLE=1`. Se o desktop
   oculto não puder ser usado, a execução é recusada (sem fallback visível).
   O guard é idempotente: no filho já oculto (ou num worker xdist herdado)
   devolve None e a coleta segue normal.
2. Motor do servidor STT local: o estado de módulo (`local_stt_engine`) vem da
   consulta a `/health`. Sem reset entre testes, um teste que instancia o app
   ou simula o Nemotron contamina os seguintes. Cada teste começa em
   **Granite** — o padrão histórico do app — e decide o seu motor
   explicitamente quando precisa do Nemotron.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
for _pasta in (RAIZ / "src", RAIZ / "scripts"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))


def pytest_addoption(parser):
    parser.addoption(
        "--visible",
        action="store_true",
        help="deliberado: rodar os testes na área de trabalho visível (debug)",
    )


def pytest_configure(config):
    """Relança no desktop oculto antes da coleta; nunca roda visível no escuro."""
    import hidden_desktop

    visible = bool(getattr(config.option, "visible", False))
    # O pytest ja substituiu sys.stdout pela captura dele: sem suspender, o
    # filho herdaria o handle temporario da captura e a saida se perderia
    # (o codigo de saida se preserva, mas o relatorio sumiria).
    capman = config.pluginmanager.getplugin("capturemanager")
    suspended = False
    if capman is not None and hasattr(capman, "suspend_global_capture"):
        capman.suspend_global_capture(in_=False)
        suspended = True
    completed = None
    try:
        # Captura explicita: a duplicacao do handle de stdout nao e confiavel
        # sob a captura do pytest. A saida do filho e impressa ainda com a
        # captura suspensa, direto no stdout/stderr reais.
        completed = hidden_desktop.reexec_in_hidden_desktop(
            visible=visible, capture_output=True)
        if completed is not None:
            if completed.stdout:
                sys.stdout.write(completed.stdout)
                sys.stdout.flush()
            if completed.stderr:
                sys.stderr.write(completed.stderr)
                sys.stderr.flush()
    finally:
        if suspended:
            capman.resume_global_capture()
    if completed is not None:
        pytest.exit(
            f"testes executados no desktop oculto SigGates (exit={completed.returncode})",
            returncode=completed.returncode,
        )


@pytest.fixture(autouse=True)
def _motor_local_limpo():
    """Zera o modelo anunciado antes e depois de cada teste."""
    from providers import set_local_granite_model_id

    set_local_granite_model_id("")
    yield
    set_local_granite_model_id("")
