"""O painel FFmpeg mais caro só é montado ao abrir a aba, uma vez."""
from __future__ import annotations

import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "src"))
import sig_app


class LazyFfmpegUnitTests(unittest.TestCase):
    def _app(self):
        app = object.__new__(sig_app.SigApp)
        app._lazy_tabs_built = set()
        app._lazy_tab_building = None
        app.ffmpeg_tools = None
        app.ffmpeg_tab = Mock()
        return app

    def test_selecionar_abre_uma_unica_vez_e_outras_abas_nao_montam(self):
        app = self._app()
        painel = object()
        with patch.object(sig_app, "FfmpegToolsPanel", return_value=painel) as factory:
            app._ensure_lazy_tab("files")
            app._ensure_lazy_tab("live")
            app._ensure_lazy_tab("ffmpeg")
            app._ensure_lazy_tab("ffmpeg")
        factory.assert_called_once_with(app.ffmpeg_tab, app)
        self.assertIs(app.ffmpeg_tools, painel)
        self.assertEqual({"ffmpeg"}, app._lazy_tabs_built)
        self.assertIsNone(app._lazy_tab_building)

    def test_falha_na_construcao_limpa_o_estado_para_permitir_nova_tentativa(self):
        app = self._app()
        painel = object()
        with patch.object(sig_app, "FfmpegToolsPanel", side_effect=[OSError("falha"), painel]) as factory:
            with self.assertRaises(OSError):
                app._ensure_lazy_tab("ffmpeg")
            self.assertIsNone(app._lazy_tab_building)
            self.assertNotIn("ffmpeg", app._lazy_tabs_built)
            app._ensure_lazy_tab("ffmpeg")
        self.assertEqual(2, factory.call_count)
        self.assertIs(app.ffmpeg_tools, painel)

    def test_fechar_sem_abrir_nao_constroi_e_fechar_aberto_desliga_painel(self):
        def app_fechavel():
            app = SimpleNamespace(
                root=Mock(), _app_closing=False,
                normal_record_cancel_event=Mock(), normal_record_stop_event=Mock(),
                _invalidate_local_session=Mock(), live_full_pcm_path=None,
                live_state="idle", normal_recording=False, assistant_busy=False,
                running=False, ffmpeg_tools=None,
            )
            return app

        app = app_fechavel()
        with patch.object(sig_app, "FfmpegToolsPanel") as factory:
            sig_app.SigApp._on_close(app)
        factory.assert_not_called()
        app.root.destroy.assert_called_once()

        painel = Mock()
        app = app_fechavel()
        app.ffmpeg_tools = painel
        sig_app.SigApp._on_close(app)
        painel.shutdown.assert_called_once_with()
        app.root.destroy.assert_called_once()


class LazyFfmpegIntegrationTests(unittest.TestCase):
    def test_abrir_aba_montada_mapeia_e_dispara_recuperacao_sem_construir_antes(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            env = {"APPDATA": tmp, "LOCALAPPDATA": tmp, "TEMP": tmp, "TMP": tmp}
            ofertas = []
            root = None
            try:
                with patch.dict(os.environ, env), patch.object(
                    sig_app.FfmpegToolsPanel, "_load_available_accelerations", lambda _self: None
                ), patch.object(
                    sig_app.FfmpegToolsPanel, "_offer_ffmpeg_recovery",
                    lambda painel: ofertas.append(painel),
                ), patch.object(
                    sig_app.SigApp, "_start_update_check", lambda _self: None,
                ):
                    root = tk.Tk()
                    root.withdraw()
                    app = sig_app.SigApp(root)
                    self.assertIsNone(app.ffmpeg_tools)
                    self.assertEqual([], app.ffmpeg_tab.winfo_children())
                    self.assertEqual([], ofertas)
                    app.select_main_tab("ffmpeg")
                    painel = app.ffmpeg_tools
                    self.assertIsNotNone(painel)
                    self.assertEqual(1, len(app.ffmpeg_tab.winfo_children()))
                    root.deiconify()
                    root.update()
                    self.assertEqual([painel], ofertas)
                    app.select_main_tab("live")
                    app.select_main_tab("ffmpeg")
                    root.update()
                    self.assertIs(app.ffmpeg_tools, painel)
                    self.assertEqual(1, len(app.ffmpeg_tab.winfo_children()))
                    app._on_close()
                    root = None
            finally:
                if root is not None:
                    try:
                        root.destroy()
                    except tk.TclError:
                        pass


if __name__ == "__main__":
    unittest.main()
