"""Orçamento, progresso consolidável e encerramento da fila da aba Converter."""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import video_convert_tab as vct
from video_convert_tab import UI_QUEUE_POLL_MS, VideoConvertTab


class _Clock:
    """Relógio/timer determinísticos: nenhuma thread, janela ou espera real."""

    def __init__(self):
        self.now = 0.0
        self._serial = 0
        self.timers = {}
        self.delays = []
        self.reports = []

    def monotonic(self):
        return self.now

    def after(self, delay, callback):
        self._serial += 1
        self.timers[self._serial] = (self.now + delay, callback)
        self.delays.append(delay)
        return self._serial

    def after_cancel(self, token):
        self.timers.pop(token, None)

    def report_callback_exception(self, exc_type, exc, traceback):
        self.reports.append((exc_type, str(exc)))

    def next_tick(self):
        token = min(self.timers, key=lambda key: (self.timers[key][0], key))
        due, callback = self.timers.pop(token)
        self.now = due
        callback()


class VideoUiQueueTests(unittest.TestCase):
    def setUp(self):
        clock = self.clock = _Clock()
        patcher = patch.object(vct.time, "monotonic", clock.monotonic)
        patcher.start()
        self.addCleanup(patcher.stop)
        panel = self.panel = object.__new__(VideoConvertTab)
        panel._closed = False
        panel._ui_queue = __import__("queue").Queue()
        panel._ui_queue_lock = threading.Lock()
        panel._ui_pending_progress = {}
        panel._ui_poll_after_id = None
        panel.root = clock
        self.stubs = {"_invalidate_probes": lambda: None,
                      "_cancel_keyframe_scan": lambda: None,
                      "_release_player": lambda: None}
        for name, stub in self.stubs.items():
            setattr(panel, name, stub)
        panel._ensure_ui_poll()

    def test_orcamento_para_no_meio_do_backlog_e_reagenda_em_um_ms(self):
        done = []
        for index in range(6):
            def callback(index=index):
                done.append(index)
                self.clock.now += 0.004
            self.panel._post_ui(callback)
        self.assertEqual([UI_QUEUE_POLL_MS], self.clock.delays)
        self.clock.next_tick()
        self.assertEqual([0, 1, 2], done, "o primeiro tick deveria parar após estourar 12 ms")
        self.assertEqual(1, self.clock.delays[-1])
        self.clock.next_tick()
        self.assertEqual(list(range(6)), done)
        self.assertEqual(UI_QUEUE_POLL_MS, self.clock.delays[-1])

    def test_callback_longo_executa_inteiro_mas_nao_sonega_o_proximo_tick(self):
        done = []

        def longa():
            done.append("longa")
            self.clock.now += 0.2

        self.panel._post_ui(longa)
        self.panel._post_ui(lambda: done.append("seguinte"))
        self.clock.next_tick()
        self.assertEqual(["longa"], done)
        self.assertEqual(1, self.clock.delays[-1])
        self.clock.next_tick()
        self.assertEqual(["longa", "seguinte"], done)

    def test_fila_vazia_volta_ao_intervalo_normal_sem_pollings_extras(self):
        self.clock.next_tick()
        self.assertEqual([UI_QUEUE_POLL_MS, UI_QUEUE_POLL_MS], self.clock.delays)
        self.assertEqual(1, len(self.clock.timers))

    def test_erro_e_isolado_por_mensagem_e_reporter_quebrado_nao_para_a_fila(self):
        for broken_reporter in (False, True):
            with self.subTest(broken_reporter=broken_reporter):
                self.setUp()
                done = []
                if broken_reporter:
                    self.clock.report_callback_exception = lambda *_args: (_ for _ in ()).throw(
                        RuntimeError("relatório quebrado"))

                def raises():
                    raise ValueError("primeiro")

                self.panel._post_ui(raises)
                self.panel._post_ui(lambda: done.append("depois"))
                self.clock.next_tick()
                self.assertEqual(["depois"], done)
                self.assertTrue(self.clock.timers, "o erro não pode interromper o agendamento")
                if not broken_reporter:
                    self.assertEqual([(ValueError, "primeiro")], self.clock.reports)

    def test_so_progresso_com_chave_explicita_e_consolidado(self):
        calls = []
        for index in range(5):
            self.panel._post_ui_progress(lambda index=index: calls.append(("progresso", index)), "item")
        self.panel._post_ui(lambda: calls.append(("concluido",)))
        self.panel._post_ui(lambda: calls.append(("cancelado",)))
        self.panel._post_ui(lambda: calls.append(("resumo",)))
        self.clock.next_tick()
        self.assertEqual([("progresso", 4), ("concluido",), ("cancelado",), ("resumo",)], calls)
        # Chave livre depois de consumida e isolamento entre chaves diferentes.
        self.panel._post_ui_progress(lambda: calls.append(("progresso", 6)), ("item", 0))
        self.panel._post_ui_progress(lambda: calls.append(("progresso", 5)), ("item", 1))
        self.clock.next_tick()
        self.assertEqual([("progresso", 6), ("progresso", 5)], calls[-2:])

    def test_cancelamento_e_callbacks_sem_chave_nao_sao_descartados_pelo_limite(self):
        cancel = threading.Event()
        calls = []

        def progresso():
            calls.append("progresso")
            self.clock.now += 0.05

        self.panel._post_ui(progresso)
        self.panel._post_ui(lambda: (cancel.set(), calls.append("Cancelado")))
        self.panel._post_ui(lambda: calls.append("final"))
        self.panel._post_ui(lambda: calls.append("resumo"))
        self.clock.next_tick()
        self.assertEqual(["progresso"], calls)
        self.clock.next_tick()
        self.assertEqual(["progresso", "Cancelado", "final", "resumo"], calls)
        self.assertTrue(cancel.is_set())
        self.assertTrue(self.clock.timers)

    def test_shutdown_cancela_agenda_e_nenhuma_mensagem_antiga_roda(self):
        done = []
        self.panel._post_ui(lambda: done.append("normal"))
        self.panel._post_ui_progress(lambda: done.append("progresso"), "chave")
        self.panel.shutdown()
        self.assertEqual({}, self.clock.timers)
        self.panel._post_ui(lambda: done.append("novo"))
        self.panel._post_ui_progress(lambda: done.append("novo keyed"), "outra")
        self.assertEqual([], done)
        self.assertEqual(0, self.panel._ui_queue.qsize())
        self.panel._poll_ui_queue()
        self.assertEqual([], done)
        self.assertEqual({}, self.clock.timers)

    def test_shutdown_dentro_do_callback_interrompe_o_resto_do_tick(self):
        done = []

        def fechar():
            done.append("fechando")
            self.panel.shutdown()

        self.panel._post_ui(fechar)
        self.panel._post_ui(lambda: done.append("nunca"))
        self.panel._post_ui_progress(lambda: done.append("nunca keyed"), "final")
        self.clock.next_tick()
        self.assertEqual(["fechando"], done)
        self.assertEqual({}, self.clock.timers)
        self.assertIsNone(self.panel._ui_poll_after_id)

    def test_post_sem_chave_continua_enfileirando_o_mesmo_callback(self):
        panel = object.__new__(VideoConvertTab)
        panel._closed = False
        panel._ui_queue = __import__("queue").Queue()
        callback = lambda: None
        panel._post_ui(callback)
        self.assertIs(callback, panel._ui_queue.get_nowait())


if __name__ == "__main__":
    unittest.main()
