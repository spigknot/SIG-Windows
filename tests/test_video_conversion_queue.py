"""Testes do motor adaptativo, sem Tk nem processos FFmpeg."""

import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event, get_ident
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import video_conversion_queue  # noqa: E402
from domain_models import Cancelled  # noqa: E402
from video_conversion_queue import run_adaptive_queue  # noqa: E402

SYNC_TIMEOUT = 5


class RetryableError(Exception):
    pass


class VideoConversionQueueTest(unittest.TestCase):
    def test_publish_success_from_the_coordinator_thread(self):
        item = ["vídeo"]  # Itens genéricos não precisam ser hashable.
        result = object()
        coordinator = get_ident()
        attempts = []
        completions = []

        def attempt(entry, limit, number):
            attempts.append((entry, limit, number, get_ident()))
            return result

        final_limit = run_adaptive_queue(
            iter([item]),
            workers=3,
            cancel_check=lambda: False,
            attempt=attempt,
            retryable=self.unexpected_callback,
            on_retry=self.unexpected_callback,
            on_done=lambda entry, value: completions.append((entry, value, get_ident())),
            on_failed=self.unexpected_callback,
        )

        self.assertEqual(final_limit, 3)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0][:3], (item, 3, 1))
        self.assertNotEqual(attempts[0][3], coordinator)
        self.assertEqual(completions, [(item, result, coordinator)])

    def test_nonretryable_failure_is_terminal_without_reducing_the_limit(self):
        error = ValueError("arquivo inválido")
        coordinator = get_ident()
        decisions = []
        failures = []
        done = []

        def attempt(item, limit, number):
            if item == "inválido":
                raise error
            return item.upper()

        def retryable(item, exc):
            decisions.append((item, exc, get_ident()))
            return False

        final_limit = run_adaptive_queue(
            ["inválido", "válido"],
            workers=4,
            cancel_check=lambda: False,
            attempt=attempt,
            retryable=retryable,
            on_retry=self.unexpected_callback,
            on_done=lambda item, result: done.append((item, result)),
            on_failed=lambda item, exc: failures.append((item, exc, get_ident())),
        )

        self.assertEqual(final_limit, 4)
        self.assertEqual(decisions, [("inválido", error, coordinator)])
        self.assertEqual(failures, [("inválido", error, coordinator)])
        self.assertEqual(done, [("válido", "VÁLIDO")])

    def test_first_retry_goes_behind_pending_items_at_half_the_limit(self):
        error = RetryableError("pressão de recursos")
        coordinator = get_ident()
        attempts = []
        retries = []
        done = []

        def attempt(item, limit, number):
            attempts.append((item, limit, number))
            if item == "tentar" and number == 1:
                raise error
            return item.upper()

        final_limit = run_adaptive_queue(
            ["tentar", "bom", "outro", "pendente"],
            workers=3,
            cancel_check=lambda: False,
            attempt=attempt,
            retryable=lambda item, exc: isinstance(exc, RetryableError),
            on_retry=lambda item, exc, old, new: retries.append((item, exc, old, new, get_ident())),
            on_done=lambda item, result: done.append((item, result)),
            on_failed=self.unexpected_callback,
        )

        self.assertEqual(final_limit, 1)
        self.assertEqual(retries, [("tentar", error, 3, 1, coordinator)])
        self.assertCountEqual(attempts[:3], [(item, 3, 1) for item in ("tentar", "bom", "outro")])
        self.assertEqual(attempts[3:], [("pendente", 1, 1), ("tentar", 1, 2)])
        self.assertCountEqual(done, [(item, item.upper()) for item in ("tentar", "bom", "outro", "pendente")])

    def test_simultaneous_failures_from_one_generation_halve_only_once(self):
        first_wave = Barrier(8, timeout=SYNC_TIMEOUT)
        attempts = []
        retries = []
        done = []

        def attempt(item, limit, number):
            attempts.append((item, limit, number))
            if number == 1:
                first_wave.wait()
                if item in {0, 1}:
                    raise RetryableError(item)
            return item

        final_limit = run_adaptive_queue(
            range(8),
            workers=8,
            cancel_check=lambda: False,
            attempt=attempt,
            retryable=lambda item, exc: isinstance(exc, RetryableError),
            on_retry=lambda item, exc, old, new: retries.append((old, new)),
            on_done=lambda item, result: done.append(result),
            on_failed=self.unexpected_callback,
        )

        self.assertEqual(final_limit, 4)
        self.assertEqual(retries, [(8, 4), (4, 4)])
        self.assertCountEqual(attempts, [(i, 8, 1) for i in range(8)] + [(0, 4, 2), (1, 4, 2)])
        self.assertCountEqual(done, range(8))

    def test_refill_waits_until_in_flight_count_is_below_the_reduced_limit(self):
        initial = ["falha", 0, 1, 2, 3]
        first_wave = Barrier(len(initial), timeout=SYNC_TIMEOUT)
        release = [Event() for _ in range(4)]
        submissions = []
        snapshots = []

        class RecordingExecutor(ThreadPoolExecutor):
            def submit(self, fn, item, limit, number):
                submissions.append((item, limit, number))
                return super().submit(fn, item, limit, number)

        def attempt(item, limit, number):
            if item in initial and number == 1:
                first_wave.wait()
                if item == "falha":
                    raise RetryableError("reduzir 5 para 2")
                self.assertTrue(release[item].wait(SYNC_TIMEOUT))
            elif item == "pendente":
                release[3].set()
            return item

        def on_retry(item, exc, old, new):
            snapshots.append(tuple(submissions))
            release[0].set()

        def on_done(item, result):
            if item in (0, 1, 2):
                snapshots.append(tuple(submissions))
                if item != 2:
                    release[item + 1].set()

        with patch.object(video_conversion_queue, "ThreadPoolExecutor", RecordingExecutor):
            final_limit = run_adaptive_queue(
                [*initial, "pendente"],
                workers=5,
                cancel_check=lambda: False,
                attempt=attempt,
                retryable=lambda item, exc: isinstance(exc, RetryableError),
                on_retry=on_retry,
                on_done=on_done,
                on_failed=self.unexpected_callback,
            )

        self.assertEqual(final_limit, 2)
        self.assertEqual(snapshots, [tuple((item, 5, 1) for item in initial)] * 4)
        self.assertEqual(submissions[-2:], [("pendente", 2, 1), ("falha", 2, 2)])

    def test_current_second_failure_forces_serial_and_exhausts_on_third(self):
        errors = [RetryableError(number) for number in (1, 2, 3)]
        attempts = []
        retries = []
        failures = []

        def attempt(item, limit, number):
            attempts.append((limit, number))
            raise errors[number - 1]

        final_limit = run_adaptive_queue(
            ["vídeo"],
            workers=8,
            cancel_check=lambda: False,
            attempt=attempt,
            retryable=lambda item, exc: isinstance(exc, RetryableError),
            on_retry=lambda item, exc, old, new: retries.append((exc, old, new)),
            on_done=self.unexpected_callback,
            on_failed=lambda item, exc: failures.append((item, exc)),
        )

        self.assertEqual(final_limit, 1)
        self.assertEqual(attempts, [(8, 1), (4, 2), (1, 3)])
        self.assertEqual(retries, [(errors[0], 8, 4), (errors[1], 4, 1)])
        self.assertEqual(failures, [("vídeo", errors[2])])

    def test_failure_on_the_second_serial_attempt_is_terminal(self):
        for workers in (1, 2):
            with self.subTest(workers=workers):
                attempts = []
                retries = []
                failures = []

                def attempt(item, limit, number):
                    attempts.append((limit, number))
                    raise RetryableError(number)

                final_limit = run_adaptive_queue(
                    ["vídeo"],
                    workers=workers,
                    cancel_check=lambda: False,
                    attempt=attempt,
                    retryable=lambda item, exc: isinstance(exc, RetryableError),
                    on_retry=lambda item, exc, old, new: retries.append((old, new)),
                    on_done=self.unexpected_callback,
                    on_failed=lambda item, exc: failures.append((item, exc.args)),
                )

                self.assertEqual(final_limit, 1)
                self.assertEqual(attempts, [(workers, 1), (1, 2)])
                self.assertEqual(retries, [(workers, 1)])
                self.assertEqual(failures, [("vídeo", (2,))])

    def test_stale_second_failure_still_gets_a_serial_attempt(self):
        second_started = Event()
        reduced_to_two = Event()
        attempts = []
        retries = []
        done = []

        def attempt(item, limit, number):
            attempts.append((item, limit, number))
            if item == 0 and number == 1:
                raise RetryableError("primeira falha")
            if item == 0 and number == 2:
                second_started.set()
                self.assertTrue(reduced_to_two.wait(SYNC_TIMEOUT))
                raise RetryableError("falha de geração anterior")
            if item == "reduzir" and number == 1:
                self.assertTrue(second_started.wait(SYNC_TIMEOUT))
                raise RetryableError("falha da geração vigente")
            return item

        def on_retry(item, exc, old, new):
            retries.append((item, old, new))
            if item == "reduzir":
                reduced_to_two.set()

        final_limit = run_adaptive_queue(
            [*range(8), "reduzir"],
            workers=8,
            cancel_check=lambda: False,
            attempt=attempt,
            retryable=lambda item, exc: isinstance(exc, RetryableError),
            on_retry=on_retry,
            on_done=lambda item, result: done.append(result),
            on_failed=self.unexpected_callback,
        )

        self.assertEqual(retries, [(0, 8, 4), ("reduzir", 4, 2), (0, 2, 2)])
        self.assertEqual([entry[1:] for entry in attempts if entry[0] == 0], [(8, 1), (4, 2), (1, 3)])
        self.assertEqual(final_limit, 2)
        self.assertCountEqual(done, [*range(8), "reduzir"])

    def test_already_cancelled_does_not_consume_the_input_iterable(self):
        def items():
            self.fail("um lote já cancelado não precisa carregar a fila")
            yield "vídeo"

        with self.assertRaises(Cancelled):
            run_adaptive_queue(
                items(),
                workers=2,
                cancel_check=lambda: True,
                attempt=self.unexpected_callback,
                retryable=self.unexpected_callback,
                on_retry=self.unexpected_callback,
                on_done=self.unexpected_callback,
                on_failed=self.unexpected_callback,
            )

    def test_cancel_before_submit_does_not_start_an_attempt(self):
        cancelled = Event()

        def items():
            yield "vídeo"
            cancelled.set()  # Depois da checagem de entrada, antes de lançar.

        with self.assertRaises(Cancelled):
            run_adaptive_queue(
                items(),
                workers=2,
                cancel_check=cancelled.is_set,
                attempt=self.unexpected_callback,
                retryable=self.unexpected_callback,
                on_retry=self.unexpected_callback,
                on_done=self.unexpected_callback,
                on_failed=self.unexpected_callback,
            )

    def test_cancel_after_wait_discards_results_retries_and_joins_running_attempts(self):
        for error in (None, RetryableError("falha antes de observar o cancelamento")):
            with self.subTest(error=error):
                sibling_started = Event()
                cancel_requested = Event()
                cancel_observed = Event()
                sibling_cleaned = Event()

                def cancel_check():
                    if cancel_requested.is_set():
                        cancel_observed.set()
                        return True
                    return False

                def attempt(item, limit, number):
                    if item == "irmão":
                        sibling_started.set()
                        self.assertTrue(cancel_observed.wait(SYNC_TIMEOUT))
                        sibling_cleaned.set()
                        return "resultado tardio"
                    if item == "cancelar":
                        self.assertTrue(sibling_started.wait(SYNC_TIMEOUT))
                        cancel_requested.set()
                        if error is not None:
                            raise error
                        return "resultado descartado"
                    self.fail(f"tentativa iniciada depois de cancelar: {item}")

                with self.assertRaises(Cancelled):
                    run_adaptive_queue(
                        ["irmão", "cancelar", "pendente"],
                        workers=2,
                        cancel_check=cancel_check,
                        attempt=attempt,
                        retryable=self.unexpected_callback,
                        on_retry=self.unexpected_callback,
                        on_done=self.unexpected_callback,
                        on_failed=self.unexpected_callback,
                    )
                self.assertTrue(sibling_cleaned.is_set())

    def test_wait_observes_cancellation_even_before_any_attempt_completes(self):
        cancel_requested = Event()
        cancel_observed = Event()
        cleaned = Event()

        def cancel_check():
            if cancel_requested.is_set():
                cancel_observed.set()
                return True
            return False

        def attempt(item, limit, number):
            cancel_requested.set()
            if cancel_observed.wait(1):
                cleaned.set()
            return item

        with self.assertRaises(Cancelled):
            run_adaptive_queue(
                ["vídeo"],
                workers=1,
                cancel_check=cancel_check,
                attempt=attempt,
                retryable=self.unexpected_callback,
                on_retry=self.unexpected_callback,
                on_done=self.unexpected_callback,
                on_failed=self.unexpected_callback,
            )
        self.assertTrue(cleaned.is_set(), "o coordenador não observou o cancelamento durante wait")

    def test_cancellation_during_classification_suppresses_notification(self):
        cancelled = Event()

        def attempt(item, limit, number):
            raise RetryableError("falha durante processamento")

        for eligible in (False, True):
            with self.subTest(eligible=eligible):
                cancelled.clear()

                def retryable(item, exc):
                    cancelled.set()
                    return eligible

                with self.assertRaises(Cancelled):
                    run_adaptive_queue(
                        ["vídeo"],
                        workers=2,
                        cancel_check=cancelled.is_set,
                        attempt=attempt,
                        retryable=retryable,
                        on_retry=self.unexpected_callback,
                        on_done=self.unexpected_callback,
                        on_failed=self.unexpected_callback,
                    )

    def test_worker_cancelled_propagates_without_classification(self):
        cancelled = Cancelled("tentativa abortada")

        def attempt(item, limit, number):
            raise cancelled

        with self.assertRaises(Cancelled) as raised:
            run_adaptive_queue(
                ["vídeo", "pendente"],
                workers=1,
                cancel_check=lambda: False,
                attempt=attempt,
                retryable=self.unexpected_callback,
                on_retry=self.unexpected_callback,
                on_done=self.unexpected_callback,
                on_failed=self.unexpected_callback,
            )
        self.assertIs(raised.exception, cancelled)

    def unexpected_callback(self, *args):
        self.fail(f"callback inesperado: {args!r}")


if __name__ == "__main__":
    unittest.main()
