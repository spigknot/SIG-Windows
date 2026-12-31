"""Montagem sob demanda do editor de prompts."""
import settings_window
from prompts_panel import PromptsPanel
from tkinter import BOTH, ttk


def build_prompts(self, ui):
    # ── Aba Prompts (entre Chaves API e Avançado) ────────────────────
    # O usuario escolhe, edita e baixa os prompts de histórico,
    # oitiva e qualificação. A regra vive em `prompt_store.py`; o painel é
    # só a interface. `_reload_prompts` recarrega as constantes do app para
    # que a escolha valha na próxima requisição, sem reiniciar o SIG.
    ui.prompts_frame = ttk.Frame(
        ui.prompts_tab,
        padding=(12, 8),
        style="Settings.Inner.TFrame",
    )
    ui.prompts_frame.pack(fill=BOTH, expand=True, anchor="n")
    prompts_panel = None

    def build_prompts_panel():
        nonlocal prompts_panel
        if prompts_panel is None:
            prompts_panel = PromptsPanel(
                ui.prompts_frame,
                self.prompt_store,
                reload_consumer=self._reload_prompts,
                log_consumer=self._append_activity_log,
            )
            settings_window.normalize_settings_surface(ui.prompts_frame)

    ui.tab_builders["Prompts"] = build_prompts_panel
