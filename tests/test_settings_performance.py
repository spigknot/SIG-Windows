"""Abertura de Configurações: trabalho das abas ocultas fica para o primeiro clique."""
from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import sig_app  # noqa: E402


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


class SettingsPerformanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        patches = [patch.dict(os.environ, {
            "APPDATA": str(self.temp), "LOCALAPPDATA": str(self.temp),
            "USERPROFILE": str(self.temp),
        }), patch.object(sig_app, "app_base_dir", lambda: self.temp)]
        for owner, name in (
            (sig_app.FfmpegToolsPanel, "_load_available_accelerations"),
            (sig_app.SigApp, "_start_update_check"),
            (sig_app.SigApp, "_refresh_microphone_availability"),
        ):
            patches.append(patch.object(owner, name, lambda *args, **kwargs: None))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self._destroy_root)
        self.app = sig_app.SigApp(self.root)
        self.root.update_idletasks()

    def _destroy_root(self):
        try:
            for callback in self.root.tk.call("after", "info"):
                try:
                    self.root.after_cancel(callback)
                except tk.TclError:
                    pass
            self.root.destroy()
        except tk.TclError:
            pass

    def _open(self):
        before = set(self.root.winfo_children())
        self.app.open_settings()
        return next(w for w in self.root.winfo_children()
                    if isinstance(w, tk.Toplevel) and w not in before)

    def _click(self, win, label):
        button = next(w for w in _descendants(win)
                      if isinstance(w, tk.Label) and w.cget("text") == label)
        button.event_generate("<Button-1>", x=1, y=1)
        win.update_idletasks()

    def test_navegacao_preserva_pagina_e_redimensiona(self):
        win = self._open()
        try:
            pages = []
            for label in ('Modelos', 'Avançado', 'Chaves API', 'Modelos'):
                self._click(win, label)
                self.assertGreater(win.winfo_height(), 120)
                pages.append(tuple(w for w in _descendants(win) if w.winfo_ismapped()))
            self.assertEqual(pages[0], pages[-1])
            self.assertNotEqual(pages[1], pages[2])
        finally:
            win.destroy()

    def test_janela_independente_da_classe_principal(self):
        import settings_window
        self.assertIs(sig_app.settings_window, settings_window)
        self.assertTrue(callable(settings_window.create_window))

    def test_paineis_pesados_nascem_ao_abrir_a_aba_e_uma_vez(self):
        created = {"diarias": [], "prompts": []}
        original_diarias = sig_app.DiariasProfilesPanel
        original_prompts = sig_app.PromptsPanel

        class Diarias(original_diarias):
            def __init__(self, *args, **kwargs):
                created["diarias"].append(1)
                super().__init__(*args, **kwargs)

        class Prompts(original_prompts):
            def __init__(self, *args, **kwargs):
                created["prompts"].append(1)
                super().__init__(*args, **kwargs)

        with patch("settings_police.DiariasProfilesPanel", Diarias), \
                patch("settings_prompts.PromptsPanel", Prompts):
            win = self._open()
            self.assertEqual(created, {"diarias": [], "prompts": []})
            self.assertIsNone(win.diarias_profiles_panel)

            self._click(win, "Chaves API")
            self.assertEqual(created, {"diarias": [], "prompts": []})
            self._click(win, "Prompts")
            self.assertEqual(len(created["prompts"]), 1)
            self._click(win, "Prompts")
            self.assertEqual(len(created["prompts"]), 1)

            self._click(win, "Policial")
            self.assertEqual(len(created["diarias"]), 1)
            panel = win.diarias_profiles_panel
            self.assertIs(panel, self.app.diarias_profiles_panel)
            self._click(win, "Diárias")
            self.assertTrue(panel.parent.winfo_ismapped())
            panel.create_button.invoke()
            win.update_idletasks()
            self.assertTrue(panel.editor.winfo_ismapped())
            self._click(win, "Oitiva")
            self._click(win, "Policial")
            self.assertEqual(len(created["diarias"]), 1)
            win.destroy()

            # Fechar sem visitar as abas não pode reutilizar painéis destruídos.
            win = self._open()
            self.assertEqual(created, {"diarias": [1], "prompts": [1]})
            self._click(win, "Policial")
            self.assertEqual(len(created["diarias"]), 2)
            win.destroy()

    @unittest.skipUnless(os.environ.get('SIG_UI_BENCHMARK') == '1',
                         'medir isoladamente, sem concorrência da suíte paralela')
    def test_abertura_padrao_mediana_abaixo_do_orcamento(self):
        for _ in range(2):
            self._open().destroy()
            self.root.update_idletasks()
        times = []
        for _ in range(9):
            started = time.perf_counter()
            win = self._open()
            times.append((time.perf_counter() - started) * 1000)
            self.assertTrue(win.winfo_ismapped())
            self.assertGreaterEqual(win.winfo_height(), 120)
            win.destroy()
            self.root.update_idletasks()
        print(f"Configurações abertura mediana: {statistics.median(times):.1f} ms")
        self.assertLess(statistics.median(times), 400.0)


if __name__ == "__main__":
    unittest.main()
