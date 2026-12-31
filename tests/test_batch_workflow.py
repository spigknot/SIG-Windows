"""Contrato do worker de lote, com etapas simuladas e sem janela ou rede."""
from pathlib import Path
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
