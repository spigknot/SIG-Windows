"""Contrato do worker de lote, com etapas simuladas e sem janela ou rede."""
from pathlib import Path
import queue
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from sig_app import SigApp


class BatchFlowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.source = base / 'entrada.wav'
        self.source.write_bytes(b'fixture')
        self.app = app = object.__new__(SigApp)
        app.cancel_event = threading.Event()
        app._run_conversions = Mock()
        app._offer_partial_report = Mock()
        app._show_folder_button = Mock()
        self.events = []
        app._queue = lambda *msg: self.events.append(msg)
        mod = sys.modules[SigApp._workflow.__module__]
        for name, value in [('app_base_dir', base), ('selected_transcription_server', {'name': 'local'})]:
            stub = patch.object(mod, name, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)

    def convert(self):
        self.app._workflow([self.source], 'ready', True, False, 'Off', False, False, '1', {})

    def test_cancel_after_conversion_offers_partial_once(self):
        self.app._run_conversions.side_effect = lambda *a, **kw: self.app.cancel_event.set()
        self.convert()
        self.app._offer_partial_report.assert_called_once()
        self.assertEqual(self.events[1:], [('job', self.source, 'Cancelado'),
                                           ('status', 'Cancelado.'), ('done',)])

    def test_failure_finalizes_once(self):
        self.app._run_conversions.side_effect = RuntimeError('falha na conversão')
        self.convert()
        self.assertEqual(self.events[1:], [('status', 'Erro: falha na conversão'), ('done',)])

    def test_worker_requests_folder_through_queue_before_done(self):
        self.convert()
        self.app._show_folder_button.assert_not_called()
        self.assertEqual(self.events[1:], [('status_silent', 'Convertido.'), ('progress', 100),
                                           ('show_folder',), ('done',)])
        self.app._log_drain = {}
        self.app._dispatch_ui_messages([self.events[-2]])
        self.app._show_folder_button.assert_called_once_with(visible=True)

    def test_workflow_owned_by_batch_module(self):
        import batch_workflow
        self.assertIs(SigApp._workflow, batch_workflow._workflow)

    def test_real_queue_delivers_folder_then_done_on_ui_thread(self):
        app = self.app
        del app._queue  # usar a fila real de SigApp, sem o coletor de setUp
        app.ui_queue = queue.Queue()
        app.running = True
        app.root = Mock()
        app._append_activity_log = Mock()
        app._finish_activity_step = Mock()
        app._set_activity_status = Mock()
        app.progress_var = Mock()
        app._convert_only_changed = Mock()
        app._draw_action_button = Mock()
        app._draw_save_button = Mock()
        calls = []
        app._show_folder_button.side_effect = lambda **kw: calls.append(
            ('folder', kw['visible'], app.running, threading.current_thread()))
        app._set_controls_state = lambda state: calls.append(
            ('controls', state, app.running, threading.current_thread()))

        worker = threading.Thread(target=self.convert, daemon=True)
        worker.start()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertTrue(app.running)
        self.assertEqual(calls, [])
        # Um item por ciclo para testar também a retomada entre pasta e done.
        with patch('time.perf_counter', side_effect=range(100)):
            for _ in range(5):
                app._poll_ui_queue()
        ui = threading.current_thread()
        self.assertEqual(calls, [('folder', True, True, ui), ('controls', 'normal', False, ui)])
        app.progress_var.set.assert_called_once_with(100)
        app._set_activity_status.assert_called_once_with('Convertido.', log=False)
        app._append_activity_log.assert_not_called()
        self.assertFalse(app._ui_pending)
        self.assertTrue(app.ui_queue.empty())


class BatchControlTests(unittest.TestCase):
    def test_cancel_signals_all_workers_and_tolerates_finished_process(self):
        app = object.__new__(SigApp)
        app.status_var = Mock()
        app.cancel_event = threading.Event()
        app.normal_record_cancel_event = threading.Event()
        app.normal_record_stop_event = threading.Event()
        app.uploader = None
        remote = Mock()
        app.uploaders = [None, remote]
        app.process_lock = threading.Lock()
        finished, running = Mock(), Mock()
        finished.terminate.side_effect = ProcessLookupError()
        app.active_processes = [finished, running]
        app.cancel_current_run()
        app.status_var.set.assert_called_once_with('Cancelando...')
        for event in (app.cancel_event, app.normal_record_cancel_event, app.normal_record_stop_event):
            self.assertTrue(event.is_set())
        remote.cancel.assert_called_once_with()
        finished.terminate.assert_called_once_with()
        running.terminate.assert_called_once_with()

    def test_throttling_preserves_final_line_and_zip_owns_its_bar(self):
        app = object.__new__(SigApp)
        events = []
        app._queue = lambda *msg: events.append(msg)
        with patch('time.perf_counter', return_value=10):
            for done in (1, 2, 3):
                app._queue_phase_progress('ZIP', done, 3, 'zip', 8, update_progress=False)
        self.assertEqual([m[0] for m in events], ['activity_line', 'status_silent'] * 2)
        self.assertIn('1/3', events[0][2])
        self.assertIn('3/3', events[2][2])
        self.assertEqual(events[2][3], 'vad_total')

    def test_control_module_owns_progress_and_partial_report(self):
        import batch_control
        for name in ('_queue_phase_progress', '_queue_pipeline_progress', '_offer_partial_report'):
            self.assertIs(getattr(SigApp, name), getattr(batch_control, name))
