"""Vacinas do timeout do modelo secundário ao vivo e dos callbacks atrasados.

O defeito: com o modelo 2 ainda processando 45 s após o Parar,
``_wait_for_secondary_live_output`` zerava ``live_finish_waiting`` e chamava
``_finish_live_output``, que agendava OUTRA espera de 45 s — a finalização
nunca acontecia e o aviso de timeout se repetia. Callbacks de uma sessão
secundária cancelada/substituída também podiam escrever na sessão seguinte.

Executar via desktop oculto:
    python scripts/hidden_desktop.py -- <python> -m unittest \
        tests.test_live_secondary_timeout
"""
from __future__ import annotations

import json
import queue
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import sig_app  # noqa: E402
from tests.test_local_asr_ui import BaseTkTest


class FakeDoneEvent:
    """Evento cujo wait retorna na hora (simula expiração sem dormir)."""

    def __init__(self):
        self._set = False
        self.wait_calls = []

    def is_set(self):
        return self._set

    def set(self):
        self._set = True

    def clear(self):
        self._set = False

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        return self._set


def bare_app():
    app = object.__new__(sig_app.SigApp)
    app.live_secondary_session = object()
    app.live_secondary_active = True
    app.live_secondary_done_event = FakeDoneEvent()
    app.live_secondary_finish_deadline = None
    app.live_finish_waiting = False
    app.live_secondary_thread = None
    app.live_secondary_audio_queue = queue.Queue()
    app.live_secondary_lock = threading.RLock()
    app.live_secondary_committed_text = "texto recebido do modelo 2"
    app.live_secondary_draft_text = "rascunho"
    app.live_secondary_generation = 0
    app.live_thread = None
    app.live_capture_finish_waiting = False
    app.live_output_finished = False
    app.live_abort_event = threading.Event()
    app.live_stop_event = threading.Event()
    app.live_streaming_wav = False
    app.live_refinement_wav = None
    app.live_ws_finalize_pending = False
    app.live_started_at = 0.0
    app.live_audio_session = object()
    app._queue = Mock()
    return app


def captured_wait(thread_cls):
    """Extrai (target, args) da Thread agendada pelo _finish_live_output."""
    kwargs = thread_cls.call_args.kwargs
    return kwargs["target"], kwargs.get("args", ())


def timeout_statuses(app):
    return [call.args[1] for call in app._queue.call_args_list
            if call.args and call.args[0] == "status"
            and "não concluiu" in str(call.args[1])]


class SecondaryTimeoutTest(unittest.TestCase):
    def test_timeout_finaliza_uma_vez_sem_reagendar_e_preserva_texto(self):
        app = bare_app()
        with patch.object(sig_app.threading, "Thread") as thread_cls:
            app._finish_live_output()
            self.assertEqual(thread_cls.call_count, 1)
            self.assertTrue(app.live_finish_waiting)
            target, args = captured_wait(thread_cls)
            # Simula os 45 s decorridos: deadline no passado.
            app.live_secondary_finish_deadline = time.monotonic() - 1
            target(*args)
            # A finalização por timeout NÃO pode agendar outra espera.
            self.assertEqual(thread_cls.call_count, 1)
        self.assertTrue(app.live_output_finished)
        self.assertEqual(app.live_secondary_committed_text,
                         "texto recebido do modelo 2")
        self.assertEqual(app.live_secondary_draft_text, "rascunho")
        self.assertEqual(len(timeout_statuses(app)), 1)

    def test_wait_de_sessao_antiga_nao_toca_na_sessao_nova(self):
        app = bare_app()
        with patch.object(sig_app.threading, "Thread") as thread_cls:
            app._finish_live_output()
            target, args = captured_wait(thread_cls)
            # Nova gravação começa antes de o wait antigo acordar.
            app.live_secondary_session = object()
            app.live_secondary_finish_deadline = None
            app.live_finish_waiting = True  # pertence à sessão nova
            app.live_output_finished = False
            app._queue.reset_mock()
            target(*args)
            self.assertEqual(thread_cls.call_count, 1)
        self.assertTrue(app.live_finish_waiting)
        self.assertFalse(app.live_output_finished)
        self.assertEqual(timeout_statuses(app), [])

    def test_cancelamento_nao_reagenda_nem_avisa_timeout_atrasado(self):
        app = bare_app()
        with patch.object(sig_app.threading, "Thread") as thread_cls:
            app._finish_live_output()
            target, args = captured_wait(thread_cls)
            # cancel_live_mic: aborta, já finaliza a saída e vai para idle.
            app.live_abort_event.set()
            app.live_output_finished = True
            app._queue.reset_mock()
            target(*args)
            self.assertEqual(thread_cls.call_count, 1)
        self.assertEqual(timeout_statuses(app), [])
        self.assertEqual(app.live_secondary_committed_text,
                         "texto recebido do modelo 2")


class SecondaryAudioQueueTest(unittest.TestCase):
    def test_queue_secondary_audio_para_apos_cancelamento(self):
        app = bare_app()
        app.live_state = "listening"
        app.live_abort_event.set()
        app._queue_secondary_audio(b"1234")
        self.assertTrue(app.live_secondary_audio_queue.empty())
        app.live_abort_event.clear()
        app._queue_secondary_audio(b"1234")
        self.assertEqual(app.live_secondary_audio_queue.get_nowait(), b"1234")


class _FakeWSApp:
    instances: list = []
    created = threading.Event()

    def __init__(self, _url, header=None, on_message=None, on_error=None,
                 on_close=None):
        self.on_message = on_message
        self.sent = []
        self.ready_evt = threading.Event()
        self._release = threading.Event()
        _FakeWSApp.instances.append(self)
        _FakeWSApp.created.set()

    def run_forever(self, **_kwargs):
        self.on_message(self, json.dumps({"type": "transcript.created"}))
        self.ready_evt.set()
        self._release.wait(10)

    def send(self, data, opcode=None):
        self.sent.append(data)

    def close(self):
        self._release.set()


class SecondaryLateCallbackTest(unittest.TestCase):
    def test_worker_grok_atrasado_nao_escreve_na_sessao_nova(self):
        app = object.__new__(sig_app.SigApp)
        old_session = object()
        app.settings = {}
        app.live_diarize_var = SimpleNamespace(get=lambda: False)
        app.live_secondary_session = old_session
        app.live_secondary_thread = None
        app.live_abort_event = threading.Event()
        app.live_stop_event = threading.Event()
        app.live_stop_event.set()
        app.live_secondary_lock = threading.RLock()
        app.live_secondary_committed_text = "novo"
        app.live_secondary_draft_text = ""
        app.live_secondary_generation = 0
        app.live_secondary_audio_queue = queue.Queue()
        app.live_secondary_done_event = threading.Event()
        app.live_secondary_active = True
        app.live_state = "listening"
        app._queue = Mock()
        app._format_grok_diarized_transcript = lambda _event, text: text

        fake_ws = types.ModuleType("websocket")
        fake_ws.WebSocketApp = _FakeWSApp
        fake_ws.ABNF = SimpleNamespace(OPCODE_BINARY=2)
        _FakeWSApp.instances.clear()
        _FakeWSApp.created.clear()

        thread = threading.Thread(
            target=app._secondary_live_worker,
            args=({"grok_api_key": "x"},), daemon=True)
        app.live_secondary_thread = thread
        try:
            with patch.dict(sys.modules, {"websocket": fake_ws}), \
                 patch.object(sig_app, "selected_transcription_server",
                              return_value={}), \
                 patch.object(sig_app, "is_grok_transcription",
                              return_value=True), \
                 patch.object(sig_app, "grok_language_param", return_value=""), \
                 patch.object(sig_app, "grok_diarize_query", return_value=False):
                thread.start()
                self.assertTrue(_FakeWSApp.created.wait(5))
                ws = _FakeWSApp.instances[0]
                self.assertTrue(ws.ready_evt.wait(5))
                # A sessão é substituída antes de o worker antigo responder.
                app.live_secondary_session = object()
                ws.on_message(ws, json.dumps({
                    "type": "transcript.partial", "text": "parcial atrasado",
                    "is_final": False}))
                ws.on_message(ws, json.dumps({
                    "type": "transcript.done", "text": "atrasado"}))
                thread.join(5)
            self.assertFalse(thread.is_alive())
        finally:
            app.live_abort_event.set()
            for ws in _FakeWSApp.instances:
                ws.close()
        self.assertEqual(app.live_secondary_committed_text, "novo")
        self.assertEqual(app.live_secondary_draft_text, "")
        exibidos = [call.args[1] for call in app._queue.call_args_list
                    if call.args and call.args[0] == "live_display_2"]
        self.assertNotIn("atrasado", exibidos)
        self.assertNotIn("novo\nparcial atrasado", exibidos)


class SecondaryHttpSnapshotTest(unittest.TestCase):
    def test_secundario_nao_envia_wav_se_cancelado_durante_fechamento(self):
        app = bare_app()
        app.live_streaming_wav = True
        app.live_stop_event.set()
        app.live_wav_ready = Mock()
        def cancelar(timeout):
            app.live_abort_event.set()
            app.live_secondary_session = object()
            return True
        app.live_wav_ready.wait.side_effect = cancelar
        with patch.object(app, '_transcribe_secondary_definitive') as send:
            app._secondary_http_live_worker({})
            app.live_wav_ready.wait.assert_called_once()
            send.assert_not_called()

    def test_websocket_secundario_reutiliza_wav_sem_remover_estrela(self):
        app = bare_app()
        app.live_interval_ms = 1000
        app.live_streaming_wav = True
        app.live_wav_ready = threading.Event()
        app.live_wav_ready.set()
        app.live_stop_event.set()
        app.live_secondary_audio_queue.put(b'\x04\x00' * 700)
        with tempfile.TemporaryDirectory() as tmp, patch.object(sig_app, 'app_base_dir', return_value=Path(tmp)), \
                patch.object(sig_app, 'create_transcription_uploader') as factory, \
                patch.object(app, '_local_server_live_text', return_value='final'), \
                patch.object(sig_app, 'write_wav_from_pcm_bytes') as copy:
            app.live_refinement_wav = wav = Path(tmp) / 'estrela.wav'
            wav.write_bytes(bytes(1444))
            post = factory.return_value.post_file
            post.return_value = (200, 'final')
            app._secondary_http_live_worker({})
            copy.assert_not_called()
            self.assertEqual(post.call_args.args[1], wav)
            self.assertTrue(wav.exists())
            self.assertEqual(app.live_secondary_committed_text, 'final')

    def test_snapshot_final_de_sessao_antiga_e_descartado(self):
        app = bare_app()
        old_session = app.live_secondary_session
        app.live_secondary_session = object()
        app.live_secondary_committed_text = "novo"
        fake_uploader = Mock()
        fake_uploader.post_file.return_value = (200, "atrasado")
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(sig_app, "app_base_dir", lambda: Path(tmp)), \
             patch.object(sig_app, "create_transcription_uploader",
                          return_value=fake_uploader), \
             patch.object(sig_app.SigApp, "_local_server_live_text",
                          lambda _self, _s, _r, text: text):
            app._send_secondary_http_snapshot(
                {}, b"\x00" * 2048, True, 0, 1, session=old_session)
        self.assertEqual(app.live_secondary_committed_text, "novo")
        self.assertEqual(app.live_secondary_draft_text, "rascunho")


class SecondaryDisplayPollTest(BaseTkTest):
    def test_display_2_atrasado_descartado_e_atual_aplicado(self):
        app = self.app
        old_session = object()
        new_session = object()
        app.live_secondary_session = new_session
        app.last_live_transcript_text_2 = ""
        app._queue("live_display_2", "atrasado", old_session)
        app._poll_ui_queue()
        self.assertEqual(app.last_live_transcript_text_2, "")
        app._queue("live_display_2", "atual", new_session)
        app._poll_ui_queue()
        self.assertEqual(app.last_live_transcript_text_2, "atual")


if __name__ == "__main__":
    unittest.main()
