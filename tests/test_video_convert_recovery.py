"""Classificação e recuperação de falhas de recursos no Converter do SIG."""

import errno
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import video_convert_tab as tab
import video_conversion as vc
from ffmpeg_recovery import RecoveryJob
from ffmpeg_tools_panel import FfmpegToolsPanel, VideoAcceleration


class _FakeTracker:
    def __init__(self, app, tasks):
        self.app = app
        self.tasks = list(tasks)

    def start(self, *args, **kwargs):
        pass

    def live(self, *args, **kwargs):
        pass

    def complete(self, *args, **kwargs):
        pass

    def fail_task(self, *args, **kwargs):
        pass

    def append(self, *args, **kwargs):
        pass

    def success(self, *args, **kwargs):
        pass

    def fail(self, *args, **kwargs):
        pass


def _batch_meta():
    return vc.VideoMeta(640, 360, 0, "h264", None, None, 1000, 100, 100_000, None, 30.0, format_name="mp4")


def _batch_panel(root, job):
    panel = object.__new__(FfmpegToolsPanel)
    panel.recovery_job = job
    panel.output_dir = root / "out"
    panel.output_dir.mkdir(parents=True, exist_ok=True)
    panel.cancel_event = threading.Event()
    panel.app = SimpleNamespace(root=None, process_lock=threading.Lock(), active_processes=set())
    panel.worker_options = {}
    panel.task_tracker = None
    panel._worker_candidate_outputs = []
    panel._worker_custom_summary = None
    panel._append_log = lambda *args, **kwargs: None
    panel._show_batch_result = lambda *args, **kwargs: None
    panel._publication_lock = threading.Lock()
    return panel


def _batch_controller(panel):
    ctrl = object.__new__(tab.VideoConvertTab)
    ctrl.panel = panel
    ctrl._batch_outputs = {}
    ctrl._batch_errors = {}
    ctrl._post_ui = lambda callback: None
    ctrl._prepare_batch_ui_for_run = lambda *args: None
    ctrl._update_batch_row = lambda *args, **kwargs: None
    ctrl._show_batch_result = lambda *args, **kwargs: None
    ctrl.batch_progress_var = SimpleNamespace(set=lambda value: None)
    ctrl.batch_progress_text_var = SimpleNamespace(set=lambda value: None)
    return ctrl


def _batch_result(meta):
    return {
        "encoder_used": "libx264", "used_cpu_fallback": False, "used_seq_fallback": False,
        "ffmpeg_speed": 1.0, "parallel_segments": None, "parallel_workers": None,
        "worker_limit": None, "retry_count": 0, "output_meta": meta,
    }


def _run_batch(ctrl, sources, options, callback):
    ctrl._execute_video_conversion = callback
    with (
        patch("ffmpeg_tools_panel.FfmpegTaskTracker", _FakeTracker),
        patch.object(tab.vc, "adapt_config_for_video", return_value=(options["convert_config"], ())),
        patch.object(tab.vc, "format_batch_statistics", return_value="resumo"),
    ):
        ctrl._run_batch_worker(
            sources=sources, options=options, caps=vc.EncoderCaps(), parallel=vc.ParallelConfig(), preset=None,
        )


class ConversionFailureTests(unittest.TestCase):
    def test_exhausted_sessions_decoder_memory_and_benchmark_crash_can_be_retried(self):
        retryable = (
            RuntimeError("[h264_nvenc] OpenEncodeSessionEx failed: out of memory (10)"),
            RuntimeError("InitializeEncoder failed: session limit reached"),
            RuntimeError("Error initializing filter threads: Resource temporarily unavailable"),
            RuntimeError("Error submitting a packet to the decoder: Cannot allocate memory"),
            OSError(errno.EAGAIN, "recursos indisponíveis"),
            tab._ConversionProcessError(3221225477, ""),  # 0xC0000005 medido no benchmark
        )
        for error in retryable:
            with self.subTest(error=str(error)):
                self.assertTrue(tab._is_retryable_conversion_failure(error))

    def test_bad_media_output_paths_and_invalid_options_do_not_reduce_concurrency(self):
        terminal = (
            RuntimeError("Invalid data found when processing input"),
            RuntimeError("Could not open output: No space left on device\nResource temporarily unavailable"),
            RuntimeError("Could not open file 'out of memory.mp4': No such file or directory"),
            RuntimeError("[libx265] invalid frame thread count"),
            OSError(errno.EACCES, "Permission denied"),
            tab._ConversionProcessError(1, "Conversion failed!"),
        )
        for error in terminal:
            with self.subTest(error=str(error)):
                self.assertFalse(tab._is_retryable_conversion_failure(error))

    def test_root_error_not_replaced_by_muxer_cascade_in_status(self):
        diagnostics = (
            "[h264_nvenc] OpenEncodeSessionEx failed: out of memory (10)\n"
            "[out#0/mp4] Nothing was written into output file\nConversion failed!"
        )
        error = tab._ConversionProcessError(1, diagnostics)
        self.assertIn("OpenEncodeSessionEx", str(error).splitlines()[0])
        self.assertTrue(tab._is_retryable_conversion_failure(error))
        self.assertIn("Nothing was written", error.diagnostics)


class RecoveryLifecycleTests(unittest.TestCase):
    def _batch_options(self, sources):
        meta = _batch_meta()
        return {
            "convert_metas": {str(source): vc.meta_to_dict(meta) for source in sources},
            "convert_config": vc.ConversionConfig(codec=vc.Codec.H264, audio=vc.AudioMode.NONE),
        }

    def test_worker_returning_with_cancel_flag_finishes_checkpoint_as_cancelled(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [])
            panel = object.__new__(FfmpegToolsPanel)
            panel.output_dir = root
            panel.worker_acceleration = VideoAcceleration("cpu", "CPU", "libx264")
            panel.worker_tool_uses_video_encoder = False
            panel.cancel_event = threading.Event()
            panel.recovery_job = job
            panel._worker_tool_name = ""
            panel._set_status = lambda *args, **kwargs: None
            panel.root = SimpleNamespace(after=lambda *args, **kwargs: None)
            panel.task_tracker = None

            def worker():
                panel.cancel_event.set()

            FfmpegToolsPanel._worker_wrapper(panel, worker)
            self.assertIsNone(panel.recovery_job)
            self.assertFalse(job.journal.exists())
            self.assertFalse(job.work_root.exists())

    def test_batch_cleans_item_work_on_publish_or_terminal_failure_keeping_recovery_active(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sources = [root / "um.mp4", root / "dois.mp4"]
            for source in sources:
                source.write_bytes(b"input")
            panel = _batch_panel(root, None)
            job = RecoveryJob.create(root / "registry", {"output_dir": str(panel.output_dir)}, sources)
            panel.recovery_job = job
            options = self._batch_options(sources)
            ctrl = _batch_controller(panel)
            calls = []

            def fake(**kwargs):
                source, staged = kwargs["source"], kwargs["staged_output"]
                calls.append(source.name)
                if source == sources[1]:
                    staged.write_bytes(b"partial")
                    raise RuntimeError("Invalid data found when processing input")
                staged.write_bytes(b"converted")
                return _batch_result(kwargs["meta"])

            _run_batch(ctrl, sources, options, fake)
            self.assertEqual(calls, ["um.mp4", "dois.mp4"])
            self.assertIn(str(sources[0]), ctrl._batch_outputs)
            self.assertIn(str(sources[1]), ctrl._batch_errors)
            self.assertTrue(ctrl._batch_outputs[str(sources[0])].is_file())
            self.assertEqual([], list(job.work_root.iterdir()))
            self.assertTrue(job.journal.is_file())
            self.assertEqual(job.state["status"], "running")
            self.assertIsInstance(RecoveryJob.load(job.journal), RecoveryJob)

    def test_batch_resume_does_not_reprocess_or_rename_published_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sources = [root / "um.mp4", root / "dois.mp4"]
            for source in sources:
                source.write_bytes(b"input")
            panel = _batch_panel(root, None)
            job = RecoveryJob.create(root / "registry", {"output_dir": str(panel.output_dir)}, sources)
            panel.recovery_job = job
            options = self._batch_options(sources)
            calls = []
            interrupted = {"done": False}

            def fake(**kwargs):
                source, staged = kwargs["source"], kwargs["staged_output"]
                calls.append(source.name)
                if source == sources[1] and not interrupted["done"]:
                    raise KeyboardInterrupt()
                staged.write_bytes(b"content:" + source.name.encode())
                return _batch_result(kwargs["meta"])

            first = _batch_controller(panel)
            with self.assertRaises(KeyboardInterrupt):
                _run_batch(first, sources, options, fake)
            output = first._batch_outputs[str(sources[0])]
            before = (output.read_bytes(), output.stat().st_mtime_ns)
            self.assertEqual(list(panel.output_dir.glob("*.mp4")), [output])
            interrupted["done"] = True
            calls.clear()
            resumed = _batch_controller(panel)
            _run_batch(resumed, sources, options, fake)
            self.assertEqual(calls, ["dois.mp4"])
            self.assertEqual(resumed._batch_outputs[str(sources[0])], output)
            self.assertEqual((output.read_bytes(), output.stat().st_mtime_ns), before)
            self.assertEqual(len(list(panel.output_dir.glob("*.mp4"))), 2)
            self.assertEqual(job.state["status"], "running")
            self.assertTrue(job.journal.is_file())

    def test_parallel_fallback_discards_parts_but_keeps_recovery_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            panel = _batch_panel(root, None)
            job = RecoveryJob.create(root / "registry", {"output_dir": str(panel.output_dir)}, [])
            panel.recovery_job = job
            ctrl = _batch_controller(panel)
            work_dir = panel._work_directory("convert_video", panel.output_dir)
            staged = work_dir / "saida.mp4"
            staged.write_bytes(b"partial")

            def fail_parallel(**kwargs):
                parts = kwargs["work_dir"] / "trechos_test" / "segments"
                parts.mkdir(parents=True)
                (parts / "part_00000.mkv").write_bytes(b"part")
                raise RuntimeError("falha temporaria de paralelo")

            seen = []

            def sequential(**kwargs):
                seen.append([path.name for path in work_dir.glob("trechos_*")])
                return {
                    "encoder_used": "libx264", "used_cpu_fallback": False,
                    "ffmpeg_speed": None, "output_meta": None,
                }

            ctrl._run_parallel_conversion = fail_parallel
            ctrl._run_sequential_with_cpu_fallback = sequential
            result = ctrl._execute_video_conversion(
                source=root / "src.mp4", meta=_batch_meta(), caps=vc.EncoderCaps(),
                config=vc.ConversionConfig(codec=vc.Codec.H264), parallel=vc.ParallelConfig(),
                cpu_count=2, cached_keyframes_ms=None, keyframes_scanned=False,
                work_dir=work_dir, staged_output=staged, tracker=_FakeTracker(None, []),
                convert_label="Conv", use_parallel=True, prepare_label=None, validate_label=None,
            )
            self.assertTrue(result["used_seq_fallback"])
            self.assertEqual(seen, [[]])
            self.assertEqual([], list(work_dir.glob("trechos_*")))
            self.assertTrue(work_dir.is_dir())
            self.assertTrue(job.journal.is_file())
            self.assertEqual(job.state["status"], "running")
            self.assertTrue(job.work_root.is_dir())


class OutputValidationTests(unittest.TestCase):
    @staticmethod
    def _mp4_bytes(*, faststart: bool = True) -> bytes:
        def box(kind: bytes, payload: bytes = b"") -> bytes:
            return (8 + len(payload)).to_bytes(4, "big") + kind + payload

        ftyp = box(b"ftyp", b"isom\x00\x00\x02\x00")
        moov = box(b"moov", b"meta")
        mdat = box(b"mdat", b"data")
        return ftyp + moov + mdat if faststart else ftyp + mdat + moov

    def _controller(self, result: vc.VideoMeta):
        ctrl = object.__new__(tab.VideoConvertTab)
        ctrl.panel = SimpleNamespace(cancel_event=threading.Event())
        ctrl.probe_video_metadata = lambda _path: result
        return ctrl

    def _validate(self, result: vc.VideoMeta, *, source: vc.VideoMeta, config: vc.ConversionConfig,
                  parallel: bool = False, faststart: bool = True):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "saida.mp4"
            path.write_bytes(self._mp4_bytes(faststart=faststart))
            ctrl = self._controller(result)
            return ctrl._validate_mp4_output(
                path, config, None, validate_label=None, meta=source, parallel=parallel,
            )

    def test_valid_parallel_output_checks_codec_dimensions_rotation_and_faststart(self):
        source = vc.VideoMeta(640, 360, 0, "h264", None, None, 4_000, rotation=270)
        config = vc.ConversionConfig(codec=vc.Codec.H264, short_edge=240, audio=vc.AudioMode.NONE)
        result = vc.VideoMeta(240, 426, 0, "h264", None, None, 4_000, rotation=0)
        checked = self._validate(result, source=source, config=config, parallel=True)
        self.assertEqual(checked, result)

        wrong_codec = vc.VideoMeta(240, 426, 0, "hevc", None, None, 4_000, rotation=0)
        with self.assertRaisesRegex(RuntimeError, "h264|codec"):
            self._validate(wrong_codec, source=source, config=config, parallel=True)

        wrong_dims = vc.VideoMeta(240, 424, 0, "h264", None, None, 4_000, rotation=0)
        with self.assertRaisesRegex(RuntimeError, "240|426|dimens"):
            self._validate(wrong_dims, source=source, config=config, parallel=True)

        residual_matrix = vc.VideoMeta(240, 426, 0, "h264", None, None, 4_000, rotation=270)
        with self.assertRaisesRegex(RuntimeError, "rota|matriz"):
            self._validate(residual_matrix, source=source, config=config, parallel=True)

        with self.assertRaisesRegex(RuntimeError, "faststart|moov"):
            self._validate(result, source=source, config=config, parallel=True, faststart=False)

    def test_copy_output_preserves_source_rotation_and_display_dimensions(self):
        source = vc.VideoMeta(640, 360, 0, "h264", None, None, 4_000, rotation=270)
        config = vc.ConversionConfig(codec=vc.Codec.H264, audio=vc.AudioMode.NONE)
        copied = vc.VideoMeta(640, 360, 0, "h264", None, None, 4_000, rotation=270)
        self.assertEqual(self._validate(copied, source=source, config=config), copied)

        cleared_rotation = vc.VideoMeta(640, 360, 0, "h264", None, None, 4_000, rotation=0)
        with self.assertRaisesRegex(RuntimeError, "rota|matriz"):
            self._validate(cleared_rotation, source=source, config=config)


def _cortar_request(output_dir, source):
    return {
        "tool": "Cortar", "output_dir": str(output_dir),
        "fields": {
            "cut_input": str(source), "rotate_input": None,
            "insert_main_input": None, "insert_secondary_input": None,
            "clean_input": None, "convert_input": None,
            "extract_inputs": [], "join_inputs": [], "convert_inputs": [],
        },
        "options": {}, "insertion": 0, "quality": "Alta", "speed": "Equilibrada",
        "encoder_label": "CPU", "acceleration": None, "uses_encoder": False,
    }


def _offer_panel():
    panel = object.__new__(FfmpegToolsPanel)
    panel.running = False
    panel.preview_shutting_down = False
    panel.insert_timeline = SimpleNamespace(insertion=0)
    panel.active_tool_var = SimpleNamespace(set=lambda value: None)
    panel.output_dir_var = SimpleNamespace(set=lambda value: None)
    panel._launch_ffmpeg_worker = MagicMock()
    return panel


class RecoveryOfferTests(unittest.TestCase):
    def test_cancel_postpones_without_deleting_anything(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            settings, registry = base / "settings.json", base / "ffmpeg_recovery"
            source = base / "input.mp4"
            source.write_bytes(b"input")
            job = RecoveryJob.create(registry, _cortar_request(base / "out", source), [source])
            panel = _offer_panel()
            with (
                patch("app_env.settings_path", return_value=settings),
                patch("ffmpeg_tools_panel.messagebox.askyesnocancel", return_value=None) as dialog,
                patch("ffmpeg_tools_panel.messagebox.askyesno") as old_dialog,
                patch("ffmpeg_tools_panel.messagebox.showerror") as error,
            ):
                panel._offer_ffmpeg_recovery()
            dialog.assert_called_once()
            old_dialog.assert_not_called()
            error.assert_not_called()
            self.assertTrue(job.journal.is_file())
            self.assertTrue(job.work_root.is_dir())
            panel._launch_ffmpeg_worker.assert_not_called()

    def test_explicit_discard_removes_checkpoint_and_preserves_outputs(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            settings, registry = base / "settings.json", base / "ffmpeg_recovery"
            source = base / "input.mp4"
            source.write_bytes(b"input")
            job = RecoveryJob.create(registry, _cortar_request(base / "out", source), [source])
            published = base / "out" / "published.mp4"
            published.parent.mkdir(parents=True, exist_ok=True)
            published.write_bytes(b"published")
            victim = base / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            panel = _offer_panel()
            with (
                patch("app_env.settings_path", return_value=settings),
                patch("ffmpeg_tools_panel.messagebox.askyesnocancel", return_value=False) as dialog,
                patch("ffmpeg_tools_panel.messagebox.askyesno") as old_dialog,
                patch("ffmpeg_tools_panel.messagebox.showerror") as error,
            ):
                panel._offer_ffmpeg_recovery()
            dialog.assert_called_once()
            old_dialog.assert_not_called()
            error.assert_not_called()
            self.assertFalse(job.journal.exists())
            self.assertFalse(job.work_root.exists())
            self.assertTrue(published.is_file())
            self.assertTrue(victim.is_file())

    def test_decision_affects_only_identified_job_and_shows_tool_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            settings, registry = base / "settings.json", base / "ffmpeg_recovery"
            output_dir = base / "out"
            source_a, source_b = base / "a.mp4", base / "b.mp4"
            source_a.write_bytes(b"a")
            source_b.write_bytes(b"b")
            older = RecoveryJob.create(registry, _cortar_request(output_dir, source_b), [source_b])
            newer = RecoveryJob.create(registry, _cortar_request(output_dir, source_a), [source_a])
            older.state["status"] = newer.state["status"] = "failed"
            older.save()
            newer.save()
            now = time.time()
            os.utime(older.journal, (now, now))
            os.utime(newer.journal, (now + 5, now + 5))
            panel = _offer_panel()
            with (
                patch("app_env.settings_path", return_value=settings),
                patch("ffmpeg_tools_panel.messagebox.askyesnocancel", return_value=False) as dialog,
                patch("ffmpeg_tools_panel.messagebox.showerror") as error,
            ):
                panel._offer_ffmpeg_recovery()
            message = " ".join(str(arg) for arg in dialog.call_args.args)
            self.assertIn("Cortar", message)
            self.assertIn("a.mp4", message)
            self.assertNotIn("b.mp4", message)
            self.assertFalse(newer.journal.exists())
            self.assertFalse(newer.work_root.exists())
            self.assertTrue(older.journal.is_file())
            self.assertTrue(older.work_root.is_dir())
            error.assert_not_called()

            resumed = _offer_panel()
            with (
                patch("app_env.settings_path", return_value=settings),
                patch("ffmpeg_tools_panel.messagebox.askyesnocancel", return_value=True) as dialog,
                patch("ffmpeg_tools_panel.messagebox.showerror") as error,
            ):
                resumed._offer_ffmpeg_recovery()
            self.assertIn("b.mp4", " ".join(str(arg) for arg in dialog.call_args.args))
            self.assertEqual(resumed.recovery_job.journal, older.journal)
            self.assertEqual(resumed.recovery_job.state["status"], "running")
            self.assertEqual(resumed.recovery_job.state["pid"], os.getpid())
            resumed._launch_ffmpeg_worker.assert_called_once()
            self.assertFalse(newer.journal.exists())
            error.assert_not_called()

    def test_yes_skips_invalid_journal_and_resumes_next(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            settings, registry = base / "settings.json", base / "ffmpeg_recovery"
            output_dir = base / "out"
            source = base / "input.mp4"
            source.write_bytes(b"input")
            request = {
                "tool": "Cortar", "output_dir": str(output_dir),
                "fields": {
                    "cut_input": str(source), "rotate_input": None,
                    "insert_main_input": None, "insert_secondary_input": None,
                    "clean_input": None, "convert_input": None,
                    "extract_inputs": [], "join_inputs": [], "convert_inputs": [],
                },
                "options": {}, "insertion": 0, "quality": "Alta", "speed": "Equilibrada",
                "encoder_label": "CPU", "acceleration": None, "uses_encoder": False,
            }
            valid = RecoveryJob.create(registry, request, [source])
            valid.state["status"] = "failed"
            valid.state["pid"] = 424242
            valid.save()
            invalid = RecoveryJob.create(registry, {"output_dir": str(output_dir)}, [])
            invalid.state["paths"] = {"file:bad": str(base / "victim.txt")}
            invalid.save()
            (base / "victim.txt").write_text("keep", encoding="utf-8")
            now = time.time()
            os.utime(invalid.journal, (now + 5, now + 5))
            os.utime(valid.journal, (now, now))
            panel = _offer_panel()
            with (
                patch("app_env.settings_path", return_value=settings),
                patch("ffmpeg_tools_panel.messagebox.askyesnocancel", return_value=True) as dialog,
                patch("ffmpeg_tools_panel.messagebox.askyesno") as old_dialog,
                patch("ffmpeg_tools_panel.messagebox.showerror") as error,
                patch.object(RecoveryJob, "_pid_alive", return_value=False),
            ):
                panel._offer_ffmpeg_recovery()
            dialog.assert_called_once()
            old_dialog.assert_not_called()
            error.assert_not_called()
            self.assertEqual(panel.recovery_job.journal, valid.journal)
            self.assertEqual(panel.recovery_job.state["status"], "running")
            self.assertEqual(panel.recovery_job.state["pid"], os.getpid())
            panel._launch_ffmpeg_worker.assert_called_once()
            self.assertTrue(invalid.journal.is_file())
            self.assertTrue(invalid.work_root.is_dir())
            self.assertEqual((base / "victim.txt").read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
