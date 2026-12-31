from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import release  # noqa: E402


class ValidationOutputTests(unittest.TestCase):
    def test_cronologia_com_consulta_terminando_entre_as_linhas(self):
        import tkinter as tk
        from queue import Queue
        from unittest.mock import patch
        import ui_smoke
        import sig_app

        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()
        app = sig_app.SigApp.__new__(sig_app.SigApp)
        app.root = root
        app.ui_queue = Queue()
        app.activity_log = tk.Text(root)
        app.activity_log.pack()
        app._activity_steps = {}
        app._begin_activity_step('update:check', 'Verificando atualizações')
        poll = app._poll_ui_queue

        def poll_with_update():
            poll()
            if app._run_sequence == 901:
                app._finish_activity_step('update:check', 0.4, suffix='- Não tem!')

        with patch.object(app, '_poll_ui_queue', poll_with_update), \
                patch.object(app, '_schedule_ui_queue_poll'):
            ui_smoke._check_live_line_chronology(app, root)

    def test_smoke_servidor_isola_atualizacao_sem_aceitar_duplicatas(self):
        from unittest.mock import Mock
        import ui_smoke

        app, root = Mock(), Mock()
        aviso = '05:10:40  Verificando atualizações - Não tem! (0.4s)\n'
        servidor = '05:10:40  Server-side: 1011/4004 - 14.3x\n'
        for texto in (servidor, aviso + servidor, servidor + aviso):
            app.activity_log.get.return_value = texto
            ui_smoke._check_server_line_without_audio(app, root)
        for texto in (aviso, servidor + aviso + servidor, servidor.replace('14.3x', 'errado')):
            app.activity_log.get.return_value = texto
            with self.assertRaisesRegex(RuntimeError, 'linha viva'):
                ui_smoke._check_server_line_without_audio(app, root)

    def test_release_supports_quiet_mode(self):
        args = release.parser().parse_args(
            ["release", "--version", "20260825_001", "--incremental", "--quiet"]
        )
        self.assertTrue(args.quiet)

    def test_quiet_gate_commands_are_available(self):
        for command in ("tests", "validate", "updater-v2-test", "preflight", "ui-smoke", "syntax"):
            args = release.parser().parse_args([command, "--quiet"])
            self.assertTrue(args.quiet, command)

    def test_console_safe_preserva_log_e_nao_quebra_no_cp1252(self):
        from unittest.mock import patch

        for encoding, expected in (("cp1252", "histórico ?"), ("utf-8", "histórico �")):
            with self.subTest(encoding=encoding), patch.object(sys, "stdout", encoding=encoding):
                self.assertEqual(expected, release._console_safe("histórico �"))

    def test_dialogo_modal_no_smoke_reprova_em_vez_de_travar(self):
        """No desktop oculto ninguém responde: "Retomar FFmpeg" prendeu o gate (30/12)."""
        from tkinter import messagebox

        import ui_smoke

        with self.assertRaisesRegex(RuntimeError, "Retomar FFmpeg"):
            with ui_smoke._dialogo_modal_reprova():
                self.assertIsNone(messagebox.askyesnocancel("Retomar FFmpeg", "Sim/Não/Cancelar"))
        with ui_smoke._dialogo_modal_reprova():
            pass

    def test_bounded_tail_keeps_only_recent_diagnostics(self):
        source = "\n".join(f"line-{index}" for index in range(100))
        tail = release._bounded_tail(source, max_lines=3, max_chars=100)
        self.assertEqual(tail, "line-97\nline-98\nline-99")

    def test_updater_harness_tail_is_bounded(self):
        from updater_v2.harness import _log_tail

        with tempfile.TemporaryDirectory() as temporary:
            log = Path(temporary) / "failure.log"
            log.write_text("\n".join(f"line-{index}" for index in range(100)), encoding="utf-8")
            tail = _log_tail(log, max_lines=3, max_chars=100)
        self.assertEqual(tail, "line-97\nline-98\nline-99")

    def test_release_wrapper_preserves_pipeline_failures(self):
        wrapper = (ROOT / "scripts" / "run_release_002b.sh").read_text(encoding="utf-8")
        self.assertIn("set -euo pipefail", wrapper)
        self.assertIn("--quiet", wrapper)


if __name__ == "__main__":
    unittest.main()
