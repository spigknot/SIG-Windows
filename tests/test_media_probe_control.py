"""Vacinas de controle de processos/sondas do Item 4 (timeout, cancelamento e UI)."""
from __future__ import annotations

import io
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import media_probe  # noqa: E402
from domain_models import Cancelled  # noqa: E402
from ffmpeg_tools_panel import FfmpegToolsPanel  # noqa: E402
from video_convert_tab import VideoConvertTab  # noqa: E402


class MediaProbeTimeoutTests(unittest.TestCase):
    def test_run_kills_and_waits_for_child_when_timeout_expires(self):
        real_popen = media_probe.subprocess.Popen
        created = []

        def capturing_popen(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            created.append(process)
            return process

        with patch.object(media_probe.subprocess, "Popen", side_effect=capturing_popen):
            output = media_probe._run(
                [sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.2
            )
        self.assertEqual(output, "")
        self.assertEqual(len(created), 1)
        self.assertIsNotNone(created[0].poll(), "filho não foi aguardado após o timeout")

    def test_ffprobe_probe_requests_a_timeout(self):
        fake = MagicMock(stdout="1.5\n", stderr="", returncode=0)
        with patch.object(media_probe.subprocess, "run", return_value=fake) as run:
            seconds = media_probe.probe_duration_seconds(
                Path("amostra.ogg"), ffprobe=Path(__file__), ffmpeg=None
            )
        self.assertAlmostEqual(seconds, 1.5)
        self.assertGreater(run.call_args.kwargs.get("timeout", 0), 0)


class _FakeStdout:
    def __init__(self, process):
        self.process = process
        self.closed = False

    def readline(self):
        self.process.cancel_event.set()
        return ""

    def close(self):
        self.closed = True


class _FakeExecuteProcess:
    def __init__(self, cancel_event):
        self.cancel_event = cancel_event
        self.returncode = None
        self.terminated = 0
        self.killed = 0
        self.wait_calls = []
        self.stdout = _FakeStdout(self)
        self.stderr = io.StringIO("")

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated += 1

    def kill(self):
        self.killed += 1
        self.returncode = -9

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        if self.returncode is None:
            raise subprocess.TimeoutExpired("ffmpeg", timeout)
        return self.returncode


class PanelProcessControlTests(unittest.TestCase):
    def test_probe_media_has_a_clear_timeout_error(self):
        panel = object.__new__(FfmpegToolsPanel)
        panel._ffmpeg = lambda: Path("ffmpeg.exe")
        panel._record_ffmpeg_command = lambda *args, **kwargs: None
        with patch(
            "ffmpeg_tools_panel.subprocess.run",
            side_effect=subprocess.TimeoutExpired("ffmpeg", 1),
        ) as run:
            with self.assertRaisesRegex(RuntimeError, "sonda|tempo|excedeu"):
                panel._probe_media(Path("video.mp4"))
        self.assertGreater(run.call_args.kwargs.get("timeout", 0), 0)

    def test_probe_media_cancel_check_kills_child(self):
        from domain_models import Cancelled

        panel = object.__new__(FfmpegToolsPanel)
        panel._ffmpeg = lambda: Path("ffmpeg.exe")
        panel._record_ffmpeg_command = lambda *args, **kwargs: None
        process = MagicMock()
        process.poll.side_effect = [None, -9]
        process.wait.side_effect = [subprocess.TimeoutExpired("ffmpeg", 2), 0]
        with patch("ffmpeg_tools_panel.subprocess.Popen", return_value=process):
            with self.assertRaises(Cancelled):
                panel._probe_media(Path("video.mp4"), cancel_check=lambda: True)
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_count, 2)

    def test_cancelled_execute_waits_again_after_kill(self):
        from domain_models import Cancelled

        panel = object.__new__(FfmpegToolsPanel)
        panel.cancel_event = threading.Event()
        panel.process_lock = threading.Lock()
        panel.current_process = None
        panel.app = SimpleNamespace(process_lock=threading.Lock(), active_processes=set())
        panel.task_tracker = None
        panel.acceleration = None
        panel.output_dir = Path(".")
        panel._record_ffmpeg_command = lambda *args, **kwargs: None
        panel._set_status = lambda *args, **kwargs: None
        process = _FakeExecuteProcess(panel.cancel_event)
        with patch("ffmpeg_tools_panel.subprocess.Popen", return_value=process):
            with self.assertRaises(Cancelled):
                panel._execute(["ffmpeg", "-i", "entrada.mp4", "saida.mp4"], "Teste", 1, 1, 1.0)
        self.assertEqual(process.terminated, 1)
        self.assertEqual(process.killed, 1)
        self.assertGreaterEqual(len(process.wait_calls), 2)
        self.assertIsNotNone(process.returncode)

    def test_extract_keyframes_times_out_and_kills_child(self):
        panel = object.__new__(FfmpegToolsPanel)
        panel.cancel_event = threading.Event()
        panel._ffmpeg = lambda: Path(sys.executable)
        panel._record_ffmpeg_command = lambda *args, **kwargs: None
        real = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        try:
            with patch("ffmpeg_tools_panel.KEYFRAME_SCAN_TIMEOUT_SECONDS", 0.2, create=True), \
                 patch("ffmpeg_tools_panel.subprocess.Popen", return_value=real):
                with self.assertRaisesRegex(RuntimeError, "keyframes|tempo"):
                    panel._extract_keyframes(Path("video.mp4"))
            self.assertIsNotNone(real.poll(), "ffmpeg de keyframes não foi aguardado")
        finally:
            if real.poll() is None:
                real.kill()
                real.wait(timeout=5)

    def test_smart_join_probe_times_out_and_kills_child(self):
        panel = object.__new__(FfmpegToolsPanel)
        panel.cancel_event = threading.Event()
        panel._get_ffprobe = lambda: Path("ffprobe.exe")
        panel._record_ffmpeg_command = lambda *args, **kwargs: None
        real = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        timer = threading.Timer(1.5, panel.cancel_event.set)
        timer.daemon = True
        timer.start()
        try:
            with patch("ffmpeg_tools_panel.SMART_JOIN_PROBE_TIMEOUT_SECONDS", 0.2, create=True), \
                 patch("ffmpeg_tools_panel.subprocess.Popen", return_value=real):
                with self.assertRaisesRegex(RuntimeError, "tempo|limite|analisar"):
                    panel._smart_join_probe(Path("video.mp4"))
            self.assertIsNotNone(real.poll(), "ffprobe da SmartJoin não foi aguardado")
        finally:
            timer.cancel()
            if real.poll() is None:
                real.kill()
                real.wait(timeout=5)


class _DeferredRoot:
    def __init__(self):
        self.callbacks = {}
        self.order = []
        self._next = 0

    def after(self, _delay, callback):
        self._next += 1
        self.callbacks[self._next] = callback
        self.order.append(self._next)
        return self._next

    def after_cancel(self, token):
        self.callbacks.pop(token, None)

    def pump_once(self):
        tokens = list(self.order)
        self.order.clear()
        for token in tokens:
            callback = self.callbacks.pop(token, None)
            if callback is not None:
                callback()


def _cut_panel(probe):
    panel = object.__new__(FfmpegToolsPanel)
    panel.root = _DeferredRoot()
    panel.active_tool_var = SimpleNamespace(get=lambda: "Cortar")
    panel.cut_input = None
    panel.cut_media_profile = None
    panel.cut_input_var = MagicMock()
    panel.cut_preview = object()
    panel.cut_timeline = SimpleNamespace(duration=12.5)
    panel.cut_current_var = MagicMock()
    panel.cut_play_button = object()
    panel._activate_preview = MagicMock()
    panel.cut_start_var = MagicMock()
    panel.cut_end_var = MagicMock()
    panel._fmt_seconds = lambda seconds: f"{seconds:g}"
    panel._update_cut_controls = MagicMock()
    panel._probe_media = probe
    panel._media_probe_queue = queue.Queue()
    panel._media_probe_generation = 0
    panel._media_probe_pending = 0
    panel._media_probe_after_id = None
    panel._media_probe_pending_tool = None
    return panel


class PanelAsyncProbeTests(unittest.TestCase):
    def test_select_cut_input_probes_off_ui_and_applies_after_poll(self):
        main_ident = threading.get_ident()
        seen_threads = []
        done = threading.Event()
        media = SimpleNamespace(duration=12.5)

        def probe(_path):
            seen_threads.append(threading.get_ident())
            try:
                return media
            finally:
                done.set()

        panel = _cut_panel(probe)
        with patch(
            "ffmpeg_tools_panel.filedialog.askopenfilename",
            return_value="C:/videos/entrada.mp4",
        ):
            panel.select_cut_input()
        self.assertTrue(done.wait(5), "a sonda não foi executada")
        self.assertEqual(len(seen_threads), 1)
        self.assertNotEqual(seen_threads[0], main_ident, "a sonda rodou na thread da UI")
        self.assertIsNone(panel.cut_input, "a seleção foi commitada antes da sonda")
        panel.cut_input_var.set.assert_not_called()
        panel._activate_preview.assert_not_called()
        panel.root.pump_once()
        self.assertEqual(panel.cut_input, Path("C:/videos/entrada.mp4"))
        panel.cut_input_var.set.assert_called_once_with("entrada.mp4")
        panel._activate_preview.assert_called_once()
        args = panel._activate_preview.call_args.args
        self.assertEqual(args[0], Path("C:/videos/entrada.mp4"))
        self.assertIs(args[6], media)
        self.assertIs(panel.cut_media_profile, media)
        panel.cut_start_var.set.assert_called_with("0")

    def test_stale_probe_result_is_ignored_when_selection_changes(self):
        release_a = threading.Event()
        done_a = threading.Event()
        done_b = threading.Event()
        media_a = object()
        media_b = object()

        def probe(path):
            if path.name == "a.mp4":
                try:
                    release_a.wait(timeout=1.0)
                    return media_a
                finally:
                    done_a.set()
            try:
                return media_b
            finally:
                done_b.set()

        panel = _cut_panel(probe)
        with patch(
            "ffmpeg_tools_panel.filedialog.askopenfilename",
            side_effect=["C:/v/a.mp4", "C:/v/b.mp4"],
        ):
            panel.select_cut_input()
            panel.select_cut_input()
        self.assertTrue(done_b.wait(5))
        panel.root.pump_once()
        self.assertEqual(panel.cut_input, Path("C:/v/b.mp4"))
        self.assertEqual(panel._activate_preview.call_count, 1)
        release_a.set()
        self.assertTrue(done_a.wait(5))
        panel.root.pump_once()
        self.assertEqual(panel._activate_preview.call_count, 1)
        self.assertIs(panel.cut_media_profile, media_b)


class _StubbornProcess:
    def __init__(self):
        self.returncode = None
        self.terminated = 0
        self.killed = 0
        self.wait_calls = []

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated += 1

    def kill(self):
        self.killed += 1
        self.returncode = -9

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        if self.returncode is None:
            raise subprocess.TimeoutExpired("ffprobe", timeout)
        return self.returncode


class _BlockedStdout:
    def __iter__(self):
        raise AssertionError("leitura de stdout não pode bloquear sem timeout")

    def close(self):
        pass


class _TimeoutKeyframeProcess:
    def __init__(self):
        self.stdout = _BlockedStdout()
        self.stderr = io.StringIO()
        self.returncode = None
        self.terminated = 0
        self.killed = 0
        self.wait_calls = []

    def communicate(self, timeout=None):
        raise subprocess.TimeoutExpired("ffprobe", timeout)

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated += 1

    def kill(self):
        self.killed += 1
        self.returncode = -9

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        if self.returncode is None:
            raise subprocess.TimeoutExpired("ffprobe", timeout)
        return self.returncode


class _FakePool:
    def __init__(self):
        self.shutdown_calls = []

    def shutdown(self, wait=True, cancel_futures=False):
        self.shutdown_calls.append((wait, cancel_futures))


class _FakeFuture:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        return True


class _NotifyingSet(set):
    def __init__(self, event):
        super().__init__()
        self.event = event

    def add(self, item):
        super().add(item)
        self.event.set()


def _convert_controller():
    controller = object.__new__(VideoConvertTab)
    controller.panel = SimpleNamespace(_get_ffprobe=lambda: Path("ffprobe.exe"))
    controller._probe_generation = 0
    controller._probe_lock = threading.Lock()
    controller._probe_processes = set()
    controller._batch_probe_pool = None
    controller._batch_probe_futures = []
    controller._keyframe_generation = 0
    controller._keyframe_process = None
    controller._keyframe_lock = threading.Lock()
    return controller


class VideoConvertCancellationTests(unittest.TestCase):
    def test_stop_process_escalates_to_kill_and_waits(self):
        process = _StubbornProcess()
        VideoConvertTab._stop_process(process)
        self.assertEqual(process.terminated, 1)
        self.assertEqual(process.killed, 1)
        self.assertGreaterEqual(len(process.wait_calls), 2)
        self.assertIsNotNone(process.poll())

    def test_invalidate_cancels_pending_futures_without_waiting_on_ui(self):
        controller = _convert_controller()
        future = _FakeFuture()
        pool = _FakePool()
        controller._batch_probe_futures = [future]
        controller._batch_probe_pool = pool
        process = MagicMock()
        process.poll.return_value = None
        controller._probe_processes.add(process)
        generation = controller._probe_generation
        controller._invalidate_probes()
        self.assertEqual(controller._probe_generation, generation + 1)
        self.assertTrue(future.cancelled)
        self.assertEqual(pool.shutdown_calls, [(False, True)])
        process.terminate.assert_called_once()
        process.wait.assert_not_called()
        process.kill.assert_not_called()

    def test_probe_metadata_cancels_running_process_when_generation_changes(self):
        controller = _convert_controller()
        registered = threading.Event()
        controller._probe_processes = _NotifyingSet(registered)
        real = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        errors = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "video.mp4"
            path.write_bytes(b"x")

            def worker():
                try:
                    controller.probe_video_metadata(path)
                except BaseException as exc:
                    errors.append(exc)

            try:
                with patch("video_convert_tab.subprocess.Popen", return_value=real):
                    thread = threading.Thread(target=worker, daemon=True)
                    thread.start()
                    self.assertTrue(registered.wait(5), "a sonda não registrou o processo")
                    controller._invalidate_probes()
                    thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
                self.assertTrue(errors)
                self.assertIsInstance(errors[0], Cancelled)
                self.assertIsNotNone(real.poll(), "processo da sonda não foi aguardado")
            finally:
                if real.poll() is None:
                    real.kill()
                    real.wait(timeout=5)

    def test_post_ui_only_enqueues_without_touching_tk(self):
        controller = object.__new__(VideoConvertTab)
        controller._closed = False
        controller._ui_queue = queue.Queue()
        controller.root = SimpleNamespace(
            after=MagicMock(side_effect=AssertionError("Tk chamado no worker"))
        )
        callback = lambda: None
        controller._post_ui(callback)
        self.assertIs(controller._ui_queue.get_nowait(), callback)
        controller.root.after.assert_not_called()

    def test_probe_metadata_fallback_honors_generation_cancel_check(self):
        controller = _convert_controller()
        controller.panel = SimpleNamespace(
            _get_ffprobe=lambda: None,
            running=False,
            cancel_event=threading.Event(),
            _probe_media=None,
        )
        started = threading.Event()
        errors = []

        def fake_probe(_path, *, cancel_check=None):
            self.assertIsNotNone(cancel_check)
            started.set()
            while not cancel_check():
                time.sleep(0.01)
            raise Cancelled()

        controller.panel._probe_media = fake_probe
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "video.mp4"
            path.write_bytes(b"x")

            def worker():
                try:
                    controller.probe_video_metadata(path)
                except BaseException as exc:
                    errors.append(exc)

            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            self.assertTrue(started.wait(5), "o fallback ffmpeg -i não iniciou")
            controller._invalidate_probes()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(errors)
        self.assertIsInstance(errors[0], Cancelled)

    def test_keyframe_probe_times_out_and_escalates_without_stderr_pipe(self):
        controller = _convert_controller()
        process = _TimeoutKeyframeProcess()
        with patch("video_convert_tab.KEYFRAME_SCAN_TIMEOUT_SECONDS", 0.05, create=True), \
             patch("video_convert_tab.subprocess.Popen", return_value=process) as popen:
            keyframes, scanned = controller._extract_keyframes_ms(
                Path("video.mp4"), 0, cancel_check=lambda: False
            )
        self.assertEqual((keyframes, scanned), ([], False))
        self.assertNotEqual(popen.call_args.kwargs.get("stderr"), subprocess.PIPE)
        self.assertEqual(process.terminated, 1)
        self.assertEqual(process.killed, 1)
        self.assertGreaterEqual(len(process.wait_calls), 2)


if __name__ == "__main__":
    unittest.main()
