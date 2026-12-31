import queue
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from sig_app import SigApp


class DrainTests(unittest.TestCase):
    def setUp(self):
        self.app = app = object.__new__(SigApp)
        app.root = Mock()
        app.ui_queue = queue.Queue()
        app.progress_var = Mock()
        app.activity_log = Mock()
        app.activity_log.tag_names.return_value = ()
        app._activity_log_last_line_visible = Mock(return_value=True)

    def test_scroll_once_and_preserve_reader(self):
        app = self.app
        for follow in (True, False):
            app.activity_log.reset_mock()
            app._activity_log_last_line_visible.reset_mock(return_value=False)
            app._activity_log_last_line_visible.return_value = follow
            for i in range(6):
                app._queue('activity', f'linha {i}', 'warning')
            with patch('time.perf_counter', return_value=0):
                app._poll_ui_queue()
            app._activity_log_last_line_visible.assert_called_once()
            self.assertEqual(app.activity_log.see.call_count, int(follow))
            app.activity_log.insert.assert_called_once()
            self.assertEqual([line[10:] for line in app.activity_log.insert.call_args.args[1].splitlines()],
                             [f'linha {i}' for i in range(6)])
            self.assertEqual(app.activity_log.insert.call_args.args[2], 'warning')
            self.assertEqual(app.activity_log.tag_names.call_count, int(follow))
            self.assertEqual(app.activity_log.configure.call_args.kwargs['state'], 'disabled')

    def test_bad_message_does_not_interrupt_or_drop_stream(self):
        app = self.app
        app._apply_assistant_text_partial = Mock()
        app._append_activity_log = Mock()
        for m in [('progress', 10), ('progress', 20), ('assistant_text_partial', 1),
                  ('progress', 'bad'), ('assistant_text_partial', 2), ('progress', 100), ('progress', 0)]:
            app._queue(*m)
        app._poll_ui_queue()
        self.assertEqual([c.args[0] for c in app.progress_var.set.call_args_list], [20, 100, 0])
        self.assertEqual(app._apply_assistant_text_partial.call_count, 2)
        app._append_activity_log.assert_called_once()

    def test_command_follows_collected_text_even_with_unknown_message(self):
        app = self.app
        app._queue('activity', 'antes')
        app._queue('desconhecida')
        app._queue('ffmpeg_command', 'ffmpeg -version')
        app._queue('activity', 'depois')
        with patch('time.perf_counter', return_value=0):
            app._poll_ui_queue()
        text = ''.join(c.args[1] for c in app.activity_log.insert.call_args_list)
        self.assertLess(text.index('antes'), text.index('ffmpeg -version'))
        self.assertLess(text.index('ffmpeg -version'), text.index('depois'))
        self.assertNotIn('UI queue erro', text)

    def test_dialog_failure_releases_worker_and_preserves_next_message(self):
        app = self.app
        app._append_activity_log = Mock()
        decision, ready = [False], Mock()
        app._queue('partial_report_offer', decision, ready)
        app._queue('progress', 100)
        with patch('tkinter.messagebox.askyesno', side_effect=RuntimeError('fechado')), \
             patch('time.perf_counter', return_value=0):
            app._poll_ui_queue()
        ready.set.assert_called_once_with()
        self.assertEqual(decision, [False])
        app._append_activity_log.assert_called_once_with('UI queue erro: fechado')
        app.progress_var.set.assert_called_once_with(100)

    def test_dispatch_table_covers_all_original_messages(self):
        from ui_dispatch import HANDLERS, dispatch_ui_messages
        self.assertIs(SigApp._dispatch_ui_messages, dispatch_ui_messages)
        expected = '''job tree_size status status_silent activity params_block settings_key
            ffmpeg_command activity_line batch_error prep_count partial_report_offer
            activity_step_finish progress html_ready history_saved normal_record_done
            live_display live_timestamp_data live_payload live_refinement_done live_display_2
            live_state live_error local_text_model_changed local_granite_model_changed
            assistant_text_partial assistant_text_result qualification_result qualification_error
            live_qualification_result live_qualification_error document_clipboard_ready
            document_clipboard_error document_preview_render_ready document_preview_render_error
            document_save_ready document_save_error document_viewer_ready document_viewer_error
            assistant_multi_text_result assistant_multi_error assistant_names_result assistant_task_error
            assistant_finished imei_result imei_error qrcode_shortened qrcode_shorten_error
            update_available_sync update_sync_file_progress update_sync_file_done update_not_found
            update_check_error update_progress update_error update_ready update_ready_sync show_folder done'''.split()
        self.assertEqual(set(HANDLERS), set(expected))
        for kind in expected:
            self.assertEqual(HANDLERS[kind].__name__, kind)

    def test_dispatch_uses_domain_functions_without_importing_window(self):
        import ast
        import ui_dispatch
        modules = {fn.__module__ for fn in ui_dispatch.HANDLERS.values()}
        self.assertEqual(modules, {'ui_messages_' + group for group in
                         ('activity', 'live', 'assistant', 'documents', 'tools', 'updates')})
        for name in modules | {'ui_dispatch'}:
            tree = ast.parse(Path(sys.modules[name].__file__).read_text(encoding='utf8'))
            self.assertTrue(ast.get_docstring(tree), name)
            imports = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
            imports.update(a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names)
            self.assertFalse(imports & {'sig_app', 'ui_dispatch'}, name)

    def test_budget_rearms_and_retains_order(self):
        app = self.app
        app._append_activity_log = Mock()
        for i in range(50):
            app._queue('activity', str(i))
        with patch('time.perf_counter', side_effect=iter(range(1000))):
            app._poll_ui_queue()
        self.assertLess(app._append_activity_log.call_count, 50)
        self.assertLessEqual(app.root.after.call_args.args[0], 5)
        app._queue('activity', '50')
        with patch('time.perf_counter', return_value=0):
            app._poll_ui_queue()
        self.assertEqual([c.args[0] for c in app._append_activity_log.call_args_list], list(map(str, range(51))))

    def test_coalesce_by_key_and_preserve_terminal_states(self):
        from collections import deque
        from ui_drain import drain
        messages = [('tree_size', 'x', '1'), ('job', 'x', 'Convertendo'),
                    ('activity_line', 'a', '1'), ('tree_size', 'y', '3'),
                    ('tree_size', 'x', '2'), ('job', 'x', 'Enviando'),
                    ('activity_line', 'a', '2'), ('job', 'x', 'Cancelado'),
                    ('activity_line', 'a', 'final', 'vad_total'), ('job', 'x', 'Erro no VAD'),
                    ('activity_line', 'a', '3'), ('job', 'x', 'Transcrito')]
        for message in messages:
            self.app._queue(*message)
        self.assertEqual(list(drain(self.app.ui_queue, deque(), budget=10)), messages[3:])

    def test_queue_continues_after_closed_preview_and_reentrant_poll(self):
        app = self.app
        viewer = Mock()
        viewer.winfo_exists.return_value = False
        app._append_activity_log = Mock(side_effect=lambda *_: app._poll_ui_queue())
        app._queue('document_viewer_ready', viewer, None, None, [])
        app._queue('activity', 'mensagem')
        app._queue('progress', 100)
        with patch('time.perf_counter', return_value=0):
            app._poll_ui_queue()
        app.progress_var.set.assert_called_once_with(100)
        app.root.after.assert_called_once()
