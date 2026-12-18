"""Testes de integracao reais do Converter Videos com FFmpeg/FFprobe empacotados."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import video_conversion as vc  # noqa: E402
from ffmpeg_tools_panel import FfmpegTaskTracker, FfmpegToolsPanel  # noqa: E402
from log_formatting import FFMPEG_COMMAND_BLOCK_TAG  # noqa: E402
from sig_app import SigApp  # noqa: E402
from video_encoders import ENCODER_PATH_CPU, ENCODER_PATH_GPU, PATH_LABELS  # noqa: E402

FFMPEG = ROOT / "dist" / "ffmpeg.exe"
FFPROBE = ROOT / "dist" / "ffprobe.exe"
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _run_ffmpeg(*args: str) -> None:
    subprocess.run(
        [str(FFMPEG), "-hide_banner", "-loglevel", "error", *args],
        check=True,
        capture_output=True,
        timeout=60,
        creationflags=FLAGS,
    )


@unittest.skipUnless(FFMPEG.is_file() and FFPROBE.is_file(), "dist/ffmpeg.exe e dist/ffprobe.exe indisponiveis")
class VideoConvertFfmpegIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.work = Path(cls.temp.name)

        # 1. Video padrao 1280x720 30fps 4s H.264 + AAC (keyframes a cada 1s)
        cls.hd_video = cls.work / "video com espaço (teste #1) çãõ.mp4"
        _run_ffmpeg(
            "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=4",
            "-f", "lavfi", "-i", "sine=f=440:r=48000:d=4",
            "-g", "30", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "3500k",
            "-c:a", "aac", "-b:a", "128k", "-y", str(cls.hd_video),
        )

        # 2. MKV com audio Opus (incompativel com copia direta em MP4) e sem audio
        cls.mkv_opus = cls.work / "origem_opus.mkv"
        _run_ffmpeg(
            "-f", "lavfi", "-i", "testsrc2=s=854x480:r=30:d=3.5",
            "-f", "lavfi", "-i", "sine=f=660:r=48000:d=3.5",
            "-g", "30", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "1800k",
            "-c:a", "libopus", "-b:a", "96k", "-y", str(cls.mkv_opus),
        )
        cls.silent_video = cls.work / "sem_audio.mp4"
        _run_ffmpeg(
            "-f", "lavfi", "-i", "color=c=navy:s=640x360:r=24:d=3.5",
            "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "1200k",
            "-an", "-y", str(cls.silent_video),
        )

        # 3. Video rotacionado 90 graus nos metadados (display_rotation -90 = retrato 360x640)
        rotated_raw = cls.work / "rotacionado_raw.mp4"
        _run_ffmpeg(
            "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=4",
            "-f", "lavfi", "-i", "sine=f=520:r=48000:d=4",
            "-g", "30", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "1800k",
            "-c:a", "aac", "-b:a", "128k", "-y", str(rotated_raw),
        )
        cls.rotated_video = cls.work / "rotacionado.mp4"
        _run_ffmpeg(
            "-display_rotation:v:0", "-90",
            "-i", str(rotated_raw),
            "-c", "copy", "-y", str(cls.rotated_video),
        )

        # 4. Video com capa anexada (attached_pic) no stream 0 ou 2
        cover_png = cls.work / "cover.png"
        _run_ffmpeg("-f", "lavfi", "-i", "color=c=red:s=200x200:d=0.1", "-frames:v", "1", "-y", str(cover_png))
        cls.attached_pic_video = cls.work / "com_capa.mp4"
        _run_ffmpeg(
            "-i", str(cls.silent_video),
            "-i", str(cover_png),
            "-map", "0:v", "-map", "1:v",
            "-c:v:0", "copy", "-c:v:1", "png",
            "-disposition:v:1", "attached_pic",
            "-y", str(cls.attached_pic_video),
        )

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.log_box = tk.Text(self.root, height=20, width=100)
        self.app = SimpleNamespace(
            root=self.root,
            activity_log=self.log_box,
            running=False,
            live_state="idle",
            assistant_busy=False,
            process_lock=threading.Lock(),
            active_processes=set(),
            _append_activity_log=lambda *a, **k: None,
        )
        SigApp._build_style(self.app)
        from tkinter import ttk
        parent = ttk.Frame(self.root)
        parent.pack(fill="both", expand=True)
        with (
            patch.object(FfmpegToolsPanel, "_load_available_accelerations"),
            patch.object(FfmpegToolsPanel, "_offer_ffmpeg_recovery"),
        ):
            self.panel = FfmpegToolsPanel(parent, self.app)
        self.panel._ffmpeg = lambda: FFMPEG
        self.panel._get_ffprobe = lambda: FFPROBE
        self.panel.output_dir = Path(tempfile.mkdtemp(dir=self.work, prefix="out_"))
        self.panel.output_dir_var.set(str(self.panel.output_dir))
        # Sondagem real dos encoders desta maquina (NVENC/QSV/AMF/CPU)
        profiles = self.panel._available_accelerations()
        self.panel.available_accelerations = profiles
        self.panel.acceleration_by_label = {p.label: p for p in profiles}
        self.ctrl = self.panel.convert_tab_controller
        self.panel._select_ffmpeg_tool("Converter Vídeos")
        self.root.update()

    def tearDown(self):
        if hasattr(self, "panel"):
            self.panel.shutdown()
        if hasattr(self, "root"):
            self.root.destroy()

    def _load_sync(self, path: Path) -> vc.VideoMeta:
        meta = self.ctrl.probe_video_metadata(path)
        self.ctrl.input_paths = [path]
        self.panel.convert_inputs = [path]
        self.ctrl.source_metas = {path: meta}
        self.ctrl.probe_errors = {}
        self.ctrl.input_path = path
        self.panel.convert_input = path
        self.ctrl.source_meta = meta
        self.ctrl.config = vc.build_preset(meta, self.ctrl.current_caps(), vc.Preset.CURRENT)
        self.ctrl.active_preset = vc.Preset.CURRENT
        self.ctrl.render()
        self.root.update()
        return meta

    def _load_batch_sync(self, paths: list[Path]) -> None:
        metas = {}
        errors = {}
        for p in paths:
            try:
                metas[p] = self.ctrl.probe_video_metadata(p)
            except Exception as exc:
                errors[p] = str(exc)
        self.ctrl.input_paths = list(paths)
        self.panel.convert_inputs = list(paths)
        self.ctrl.source_metas = metas
        self.ctrl.probe_errors = errors
        self.ctrl.input_path = paths[0]
        self.panel.convert_input = paths[0]
        self.ctrl.source_meta = None
        self.ctrl._probe_generation += 1
        self.ctrl._finalize_batch_probe(self.ctrl._probe_generation)
        self.root.update()

    def _run_conversion_sync(self) -> Path:
        snap = self.ctrl.capture_worker_snapshot()
        self.panel.worker_options = {
            **snap,
            "encoder_path": self.panel._encoder_path(),
            "encoder_advanced": self.panel._advanced_key(),
            "encoder_options": [
                (o.key, o.label, o.path, o.codec, o.encoder, o.priority)
                for o in self.panel.available_encoder_options
            ],
        }
        self.panel.cancel_event.clear()
        self.panel._worker_custom_summary = None
        self.panel.running = True
        try:
            self.ctrl.run_worker()
        finally:
            self.panel.running = False
        for _ in range(5):
            self.root.update()
        self.assertIsNotNone(self.ctrl.last_output_path)
        self.assertTrue(self.ctrl.last_output_path.is_file())
        return self.ctrl.last_output_path

    def test_chapters_and_title_survive_sequential_and_parallel_without_audio(self):
        import json

        metadata = self.work / 'chapters.ffmeta'
        metadata.write_text(';FFMETADATA1\ntitle=Origem\n[CHAPTER]\nTIMEBASE=1/1000\n'
                            'START=0\nEND=4000\ntitle=Abertura\n', encoding='utf-8')
        source = self.work / 'chapters.mp4'
        _run_ffmpeg('-i', str(self.hd_video), '-i', str(metadata), '-map', '0:v:0',
                    '-c', 'copy', '-map_metadata', '1', '-map_chapters', '1', '-y', str(source))
        self._load_sync(source)
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        for parallel in (False, True):
            with self.subTest(parallel=parallel):
                self.ctrl._set_custom_config(vc.ConversionConfig(
                    codec=vc.Codec.H264, short_edge=240, fps=24, audio=vc.AudioMode.NONE, speed=vc.Speed.FAST,
                ))
                self.ctrl.parallel_var.set(parallel)
                self.ctrl.parallel_segments_var.set('2')
                output = self._run_conversion_sync()
                if parallel:
                    self.assertIn('Paralelo:', self.panel._worker_custom_summary)
                data = json.loads(subprocess.check_output([
                    str(FFPROBE), '-v', 'error', '-show_chapters', '-show_format', '-show_streams',
                    '-of', 'json', str(output),
                ], timeout=30, creationflags=FLAGS))
                self.assertEqual(data['format']['tags'].get('title'), 'Origem')
                self.assertEqual([ch['tags']['title'] for ch in data['chapters']], ['Abertura'])
                self.assertNotIn('audio', [s['codec_type'] for s in data['streams']])

    def test_unicode_path_remux_and_hw_default_presets_reduce_size(self):
        meta = self._load_sync(self.hd_video)
        self.assertEqual((meta.width, meta.height), (1280, 720))

        # 1. Atual -> copia direta sem recodificar
        out_current = self._run_conversion_sync()
        self.assertIn("copy (sem recodificar)", self.panel._worker_custom_summary)
        # Comando concluido fica marcado verde no tracker do log de atividade
        self.panel.task_tracker._render()
        self.assertIn("ffmpeg_command_done", self.log_box.tag_names())

        # 2. Compartilhar -> 480p 24fps (usa HW NVENC se disponivel na maquina)
        self.ctrl.apply_preset(vc.Preset.SHARE)
        caps = self.ctrl.current_caps()
        chosen = caps.encoder(vc.Codec.H264, duration_s=4.0, width=854, height=480)
        has_hw = any(opt.path == ENCODER_PATH_GPU and opt.codec == "h264" for opt in self.panel.available_encoder_options)
        if has_hw:
            self.assertTrue(vc.is_hardware_encoder(chosen), f"Esperava HW por padrao, veio {chosen}")
        out_share = self._run_conversion_sync()
        share_meta = self.ctrl.probe_video_metadata(out_share)
        self.assertEqual((share_meta.width, share_meta.height), (854, 480))
        self.assertAlmostEqual(share_meta.fps, 24.0, delta=0.5)
        self.assertLess(out_share.stat().st_size, self.hd_video.stat().st_size)
        self.assertIn(f"Encoder: {chosen}", self.panel._worker_custom_summary)
        self.assertIn("Redução percentual:", self.panel._worker_custom_summary)

        # 3. Max compressao -> 240p 15fps AAC 96k (menor ainda que Compartilhar)
        self.ctrl.apply_preset(vc.Preset.MAXIMUM)
        out_max = self._run_conversion_sync()
        max_meta = self.ctrl.probe_video_metadata(out_max)
        self.assertEqual(min(max_meta.width, max_meta.height), 240)
        self.assertAlmostEqual(max_meta.fps, 15.0, delta=0.5)
        self.assertLess(out_max.stat().st_size, out_share.stat().st_size)
        self.assertGreater(out_current.stat().st_size, out_max.stat().st_size)

    def test_cpu_software_encoding_h264_and_hevc_with_hvc1_tag(self):
        self._load_sync(self.hd_video)
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        self.ctrl.apply_preset(vc.Preset.SHARE)

        out_x264 = self._run_conversion_sync()
        self.assertIn("Encoder: libx264", self.panel._worker_custom_summary)
        m264 = self.ctrl.probe_video_metadata(out_x264)
        self.assertEqual(m264.video_codec, "h264")

        # Trocar para HEVC nas avancadas
        self.ctrl._set_custom_config(vc.ConversionConfig(
            codec=vc.Codec.HEVC, short_edge=480, fps=24, audio=vc.AudioMode.COPY, speed=vc.Speed.FAST,
        ))
        out_x265 = self._run_conversion_sync()
        self.assertIn("Encoder: libx265", self.panel._worker_custom_summary)
        m265 = self.ctrl.probe_video_metadata(out_x265)
        self.assertEqual(m265.video_codec, "hevc")

    def test_mkv_opus_audio_converts_to_aac_and_silent_and_attached_pic_work(self):
        # MKV com audio Opus -> AAC 128 kbps automatico
        meta_opus = self._load_sync(self.mkv_opus)
        self.assertEqual(meta_opus.audio_codec, "opus")
        self.assertEqual(self.ctrl.config.audio, vc.AudioMode.AAC128)
        out_opus = self._run_conversion_sync()
        out_meta = self.ctrl.probe_video_metadata(out_opus)
        self.assertEqual(out_meta.audio_codec, "aac")

        # Video sem audio -> NONE
        self._load_sync(self.silent_video)
        self.assertEqual(self.ctrl.config.audio, vc.AudioMode.NONE)
        out_silent = self._run_conversion_sync()
        self.assertIsNone(self.ctrl.probe_video_metadata(out_silent).audio_index)

        # Video com attached_pic -> ignora capa anexada e preserva video real
        meta_pic = self._load_sync(self.attached_pic_video)
        self.assertEqual((meta_pic.width, meta_pic.height), (640, 360))
        out_pic = self._run_conversion_sync()
        pic_out_meta = self.ctrl.probe_video_metadata(out_pic)
        self.assertEqual((pic_out_meta.width, pic_out_meta.height), (640, 360))

    @staticmethod
    def _first_frame_rgb(path: Path, seconds: float = 0.5, *, vf: str | None = None) -> bytes:
        command = [
            str(FFMPEG), "-hide_banner", "-loglevel", "error", "-ss", f"{seconds:.3f}", "-i", str(path),
        ]
        if vf:
            command += ["-vf", vf]
        command += ["-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
        return subprocess.run(
            command, check=True, capture_output=True, timeout=60, creationflags=FLAGS,
        ).stdout

    def test_rotated_video_parallel_keyframes_preserves_portrait_orientation_and_audio(self):
        meta = self._load_sync(self.rotated_video)
        self.assertEqual(meta.rotation, 270)
        self.assertEqual(vc.resolutions(meta)[0], vc.Resolution(None, 360, 640))

        # Usar CPU com 2 trechos em paralelo para exercitar split + encode + concat com rotacao fisica
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        self.ctrl._set_custom_config(vc.ConversionConfig(
            codec=vc.Codec.H264, short_edge=240, fps=24, audio=vc.AudioMode.COPY, speed=vc.Speed.FAST,
        ))
        self.ctrl.parallel_var.set(True)
        self.ctrl.parallel_segments_var.set("2")
        out_parallel = self._run_conversion_sync()
        out_meta = self.ctrl.probe_video_metadata(out_parallel)
        # Retrato exato 240x426, sem matriz residual e com audio continuo presente
        self.assertEqual((out_meta.width, out_meta.height), (240, 426))
        self.assertEqual(out_meta.rotation, 0)
        self.assertIsNotNone(out_meta.audio_index)
        self.assertIn("Paralelo:", self.panel._worker_custom_summary)
        raw_info = json.loads(subprocess.run(
            [str(FFPROBE), "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json",
             str(out_parallel)],
            check=True, capture_output=True, text=True, timeout=30, creationflags=FLAGS,
        ).stdout)
        residual = [
            side.get("rotation") for side in raw_info["streams"][0].get("side_data_list", [])
            if "rotation" in side
        ]
        self.assertEqual(residual, [])
        # Orientacao exata pelos pixels: fonte autorrotacionada (padrao do FFmpeg) vs saida paralela.
        # O padrao testsrc2 e assimetrico; um giro de 180 tem a mesma geometria/matriz zerada e falharia aqui.
        reference = self._first_frame_rgb(self.rotated_video, vf="scale=240:426,setsar=1")
        actual = self._first_frame_rgb(out_parallel)
        self.assertEqual(len(actual), 240 * 426 * 3)
        self.assertEqual(len(reference), len(actual))
        diff = sum(abs(a - b) for a, b in zip(reference, actual)) / len(reference)
        self.assertLess(diff, 12.0, f"Quadros divergentes (diferença média {diff:.2f})")

    def test_hardware_runtime_failure_falls_back_automatically_to_cpu(self):
        has_hw = any(opt.path == ENCODER_PATH_GPU and opt.codec == "h264" for opt in self.panel.available_encoder_options)
        if not has_hw:
            self.skipTest("Sem encoder HW disponivel para simular fallback de hardware")
        self._load_sync(self.hd_video)
        self.ctrl.apply_preset(vc.Preset.SHARE)
        real_single = self.ctrl._run_single_ffmpeg
        calls = {"n": 0}

        def fail_hw_once(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("h264_nvenc: InitializeEncoder failed: session limit reached")
            return real_single(*args, **kwargs)

        with patch.object(self.ctrl, "_run_single_ffmpeg", side_effect=fail_hw_once):
            out = self._run_conversion_sync()
        self.assertEqual(calls["n"], 2)
        self.assertTrue(out.is_file())
        self.assertIn("fallback automático para CPU", self.panel._worker_custom_summary)
        self.assertIn("libx264", self.panel._worker_custom_summary)

    def test_cancellation_stops_ffmpeg_cleanly_without_partial_output(self):
        self._load_sync(self.hd_video)
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        self.ctrl.apply_preset(vc.Preset.BALANCED)
        self.ctrl._set_custom_config(vc.ConversionConfig(
            codec=vc.Codec.H264, short_edge=480, fps=24, audio=vc.AudioMode.AAC128, speed=vc.Speed.SLOW,
        ))
        snap = self.ctrl.capture_worker_snapshot()
        self.panel.worker_options = {
            **snap,
            "encoder_path": ENCODER_PATH_CPU,
            "encoder_advanced": "auto",
            "encoder_options": [
                (o.key, o.label, o.path, o.codec, o.encoder, o.priority)
                for o in self.panel.available_encoder_options
            ],
        }
        self.panel.cancel_event.clear()
        self.panel.running = True
        caught = []

        def run_bg():
            try:
                self.ctrl.run_worker()
            except Exception as exc:
                caught.append(exc)

        t = threading.Thread(target=run_bg, daemon=True)
        t.start()
        deadline = time.monotonic() + 5.0
        while self.panel.current_process is None and time.monotonic() < deadline and t.is_alive():
            self.root.update()
            time.sleep(0.02)
        self.panel.cancel()
        while t.is_alive() and time.monotonic() < deadline + 10.0:
            self.root.update()
            time.sleep(0.02)
        t.join(timeout=2.0)
        self.panel.running = False
        self.assertFalse(t.is_alive())
        self.assertTrue(caught and caught[0].__class__.__name__ == "Cancelled", caught)
        # Nenhum MP4 parcial publicado na pasta de saida
        self.assertEqual(list(self.panel.output_dir.glob("*.mp4")), [])

    def test_failed_resource_limited_file_rejoins_queue_without_repeating_successes(self):
        sources = [self.hd_video, self.rotated_video, self.silent_video]
        self._load_batch_sync(sources)
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        self.ctrl.apply_preset(vc.Preset.SHARE)
        self.ctrl.parallel_var.set(True)
        self.ctrl.parallel_by_files_var.set(True)
        self.ctrl.parallel_segments_var.set("3")
        attempts = {}
        lock = threading.Lock()
        run_real = self.ctrl._run_single_ffmpeg
        retried = self.rotated_video

        def run_with_one_failure(**kwargs):
            cmd = kwargs["command"]
            source = Path(cmd[cmd.index("-i") + 1])
            with lock:
                attempts[source] = attempts.get(source, 0) + 1
                fail = source == retried and attempts[source] == 1
            if fail:
                Path(cmd[-1]).write_bytes(b"partial")
                raise RuntimeError("Error initializing filter threads: Resource temporarily unavailable")
            return run_real(**kwargs)

        with patch.object(self.ctrl, "_run_single_ffmpeg", side_effect=run_with_one_failure):
            self._run_conversion_sync()

        self.assertEqual(attempts, {source: 2 if source == retried else 1 for source in sources})
        self.assertEqual(set(self.ctrl._batch_outputs), {str(source) for source in sources})
        self.assertEqual(self.ctrl._batch_errors, {})
        self.assertEqual(len(list(self.panel.output_dir.rglob("*.mp4"))), 3)
        self.assertIn("Recuperação", self.panel._worker_custom_summary)

    def test_failed_segment_rejoins_queue_and_concat_keeps_original_order(self):
        meta = self._load_sync(self.hd_video)
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        self.ctrl.apply_preset(vc.Preset.SHARE)
        self.ctrl.parallel_var.set(True)
        self.ctrl.parallel_segments_var.set("3")
        self.ctrl._cached_keyframes_ms = [0, 1000, 2000, 3000]
        self.ctrl._keyframes_scanned = True
        lock = threading.Lock()
        attempts = {}
        manifest = []
        run_real = self.ctrl._run_single_ffmpeg

        def run_with_one_failure(**kwargs):
            cmd = kwargs["command"]
            out = Path(cmd[-1])
            if out.name.startswith("chunk_"):
                with lock:
                    attempts[out.name] = attempts.get(out.name, 0) + 1
                    fail = out.name == "chunk_00000.mp4" and attempts[out.name] == 1
                if fail:
                    out.write_bytes(b"partial")
                    raise RuntimeError("Error allocating the encoder: Cannot allocate memory")
            elif "concat" in cmd:
                path = Path(cmd[cmd.index("-i") + 1])
                manifest.extend(path.read_text(encoding="utf-8").splitlines())
            return run_real(**kwargs)

        with patch.object(self.ctrl, "_run_single_ffmpeg", side_effect=run_with_one_failure):
            output = self._run_conversion_sync()

        self.assertEqual(attempts, {"chunk_00000.mp4": 2, "chunk_00001.mp4": 1, "chunk_00002.mp4": 1})
        self.assertEqual([Path(line.split("'", 2)[1]).name for line in manifest], sorted(attempts))
        output_meta = self.ctrl.probe_video_metadata(output)
        self.assertAlmostEqual(output_meta.duration_ms, meta.duration_ms, delta=150)
        self.assertIsNotNone(output_meta.audio_index)
        self.assertIn("Recuperação", self.panel._worker_custom_summary)

    def test_cancel_wins_before_commit_and_command_log_includes_progress(self):
        from ffmpeg_tools_panel import Cancelled

        self._load_sync(self.silent_video)
        publish = self.panel._publish_completed_output
        def cancel_at_commit(staged, output):
            self.panel.cancel()
            publish(staged, output)

        before = set(self.panel.output_dir.iterdir())
        with patch.object(self.panel, '_publish_completed_output', cancel_at_commit):
            with self.assertRaises(Cancelled):
                self._run_conversion_sync()
        self.assertEqual(set(self.panel.output_dir.iterdir()), before)
        self.panel.task_tracker._render()
        self.assertIn('-stats_period 0.1 -progress pipe:1 -nostats', self.log_box.get('1.0', 'end'))

    def test_batch_cancel_at_second_commit_preserves_first_output_only(self):
        from ffmpeg_tools_panel import Cancelled

        self._load_batch_sync([self.silent_video, self.hd_video])
        self.ctrl.parallel_var.set(False)
        publish = self.panel._publish_completed_output
        destinations = []

        def cancel_second(staged, output):
            destinations.append(output)
            if len(destinations) == 2:
                self.panel.cancel()
            publish(staged, output)

        with patch.object(self.panel, '_publish_completed_output', cancel_second):
            with self.assertRaises(Cancelled):
                self._run_conversion_sync()
        self.assertEqual(len(destinations), 2)
        self.assertTrue(destinations[0].is_file())
        self.assertFalse(destinations[1].exists())
        self.assertEqual(list(self.ctrl._batch_outputs.values()), destinations[:1])

    def test_tracker_marks_completed_commands_green_while_keeping_copy_block_tag(self):
        tracker = FfmpegTaskTracker(self.app, ["Convertendo vídeo"])
        cmd = [str(FFMPEG), "-hide_banner", "-y", "-i", str(self.hd_video), "-c:v", "copy", str(self.panel.output_dir / "ok.mp4")]
        tracker.command(cmd, probe=False, track_state=True)
        tracker.complete_last_command(True)
        tracker._render()
        cmd_index = self.log_box.search("$ ffmpeg", "1.0", "end")
        self.assertTrue(cmd_index)
        tags = self.log_box.tag_names(cmd_index)
        self.assertIn("ffmpeg_command_done", tags)
        self.assertIn(FFMPEG_COMMAND_BLOCK_TAG, tags)
        self.assertEqual(self.log_box.tag_cget("ffmpeg_command_done", "foreground"), "#16833a")

    def test_batch_conversion_mixed_orientations_resolutions_codecs_and_name_collision(self):
        # Cria copia com o mesmo nome em subpasta diferente para validar ausencia de sobrescrita
        sub_dir = Path(tempfile.mkdtemp(dir=self.work, prefix="dup_"))
        dup_silent = sub_dir / self.silent_video.name
        dup_silent.write_bytes(self.silent_video.read_bytes())

        batch_paths = [self.hd_video, self.rotated_video, self.mkv_opus, self.silent_video, dup_silent]
        orig_sizes = {p: p.stat().st_size for p in batch_paths}

        self._load_batch_sync(batch_paths)
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        # Compartilhar: ate 480p, ate 24 FPS
        self.ctrl.apply_preset(vc.Preset.SHARE)
        self.root.update()

        snap = self.ctrl.capture_worker_snapshot()
        self.panel.worker_options = {
            **snap,
            "encoder_path": ENCODER_PATH_CPU,
            "encoder_advanced": "auto",
            "encoder_options": [
                (o.key, o.label, o.path, o.codec, o.encoder, o.priority)
                for o in self.panel.available_encoder_options
            ],
        }
        self.panel.cancel_event.clear()
        self.panel._worker_custom_summary = None
        self.panel.running = True
        try:
            self.ctrl.run_worker()
        finally:
            self.panel.running = False
        for _ in range(5):
            self.root.update()

        # Todos os 5 arquivos geraram saidas distintas sem sobrescrita
        self.assertEqual(len(self.ctrl._batch_outputs), 5)
        out_paths = list(self.ctrl._batch_outputs.values())
        self.assertEqual(len({str(p).lower() for p in out_paths}), 5)
        for out_p in out_paths:
            self.assertTrue(out_p.is_file() and out_p.stat().st_size > 0)
        # Originais preservados intactos
        for p, sz in orig_sizes.items():
            self.assertEqual(p.stat().st_size, sz)

        # 1. hd_video (1280x720 30fps) -> 854x480 24fps
        m_hd = self.ctrl.probe_video_metadata(self.ctrl._batch_outputs[str(self.hd_video)])
        self.assertEqual((m_hd.width, m_hd.height), (854, 480))
        self.assertAlmostEqual(m_hd.fps, 24.0, delta=0.5)

        # 2. rotated_video (retrato 360x640 30fps) -> mantem retrato 360x640 (nao amplia!) e reduz para 24fps
        m_rot = self.ctrl.probe_video_metadata(self.ctrl._batch_outputs[str(self.rotated_video)])
        self.assertEqual((m_rot.width, m_rot.height), (360, 640))
        self.assertEqual(m_rot.rotation, 0)
        self.assertAlmostEqual(m_rot.fps, 24.0, delta=0.5)
        self.assertIsNotNone(m_rot.audio_index)

        # 3. mkv_opus (854x480 Opus) -> mantem 854x480 e converte audio para AAC
        m_opus = self.ctrl.probe_video_metadata(self.ctrl._batch_outputs[str(self.mkv_opus)])
        self.assertEqual((m_opus.width, m_opus.height), (854, 480))
        self.assertEqual(m_opus.audio_codec, "aac")

        # 4. silent_video (640x360 24fps sem audio) -> mantem 640x360 sem audio
        m_sil = self.ctrl.probe_video_metadata(self.ctrl._batch_outputs[str(self.silent_video)])
        self.assertEqual((m_sil.width, m_sil.height), (640, 360))
        self.assertIsNone(m_sil.audio_index)

        # Estatisticas consolidadas do lote no quadro verde da lateral esquerda
        # (root withdrawn: winfo_manager, nao winfo_ismapped)
        self.assertIn("5 de 5 convertido(s)", self.panel._worker_custom_summary)
        self.assertIn("5 de 5 convertido(s)", self.ctrl.result_stats_var.get())
        self.assertEqual(self.ctrl.result_card.winfo_manager(), "pack")
        self.assertEqual(str(self.ctrl.result_card.master), str(self.ctrl.result_pin))

    def test_batch_reports_individual_file_error_and_continues_remaining_files(self):
        bad_file = self.work / "corrompido.mp4"
        bad_file.write_bytes(b"nao e um video valido")
        self._load_batch_sync([bad_file, self.silent_video])
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        self.ctrl.apply_preset(vc.Preset.CURRENT)
        self.root.update()

        snap = self.ctrl.capture_worker_snapshot()
        self.panel.worker_options = {
            **snap,
            "encoder_path": ENCODER_PATH_CPU,
            "encoder_advanced": "auto",
            "encoder_options": [
                (o.key, o.label, o.path, o.codec, o.encoder, o.priority)
                for o in self.panel.available_encoder_options
            ],
        }
        self.panel.cancel_event.clear()
        self.panel._worker_custom_summary = None
        self.panel.running = True
        try:
            self.ctrl.run_worker()
        finally:
            self.panel.running = False
        for _ in range(5):
            self.root.update()

        self.assertIn(str(bad_file), self.ctrl._batch_errors)
        self.assertIn(str(self.silent_video), self.ctrl._batch_outputs)
        self.assertTrue(self.ctrl._batch_outputs[str(self.silent_video)].is_file())
        self.assertIn("1 de 2 convertido(s)", self.panel._worker_custom_summary)
        self.assertIn("1 falha(s)", self.panel._worker_custom_summary)
        self.assertIn("corrompido.mp4", self.panel._worker_custom_summary)

    def test_batch_parallel_by_files_converts_concurrently_without_chunk_split(self):
        batch_paths = [self.hd_video, self.rotated_video, self.mkv_opus, self.silent_video]
        self._load_batch_sync(batch_paths)
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        self.ctrl.apply_preset(vc.Preset.SHARE)
        self.ctrl.parallel_var.set(True)
        self.ctrl._on_parallel_changed()
        self.ctrl.parallel_by_files_var.set(True)
        self.ctrl._on_parallel_by_files_changed()
        self.ctrl.parallel_segments_var.set("2")
        self.root.update()

        snap = self.ctrl.capture_worker_snapshot()
        self.assertTrue(snap["convert_parallel_enabled"])
        self.assertTrue(snap["convert_parallel_by_files"])
        self.assertEqual(snap["convert_parallel_segments"], 2)

        self.panel.worker_options = {
            **snap,
            "encoder_path": ENCODER_PATH_CPU,
            "encoder_advanced": "auto",
            "encoder_options": [
                (o.key, o.label, o.path, o.codec, o.encoder, o.priority)
                for o in self.panel.available_encoder_options
            ],
        }
        self.panel.cancel_event.clear()
        self.panel._worker_custom_summary = None
        self.panel.running = True
        recorded_commands: list[list[str]] = []
        real_single = self.ctrl._run_single_ffmpeg

        def spy_single(*args, **kwargs):
            recorded_commands.append(list(kwargs["command"]))
            return real_single(*args, **kwargs)

        try:
            with patch.object(self.ctrl, "_run_single_ffmpeg", side_effect=spy_single):
                self.ctrl.run_worker()
        finally:
            self.panel.running = False
        for _ in range(5):
            self.root.update()

        self.assertEqual(len(self.ctrl._batch_outputs), 4)
        for out_p in self.ctrl._batch_outputs.values():
            self.assertTrue(out_p.is_file() and out_p.stat().st_size > 0)
        self.assertIn("4 de 4 convertido(s)", self.panel._worker_custom_summary)
        self.assertIn("Paralelo por arquivos: 2 simultâneos", self.panel._worker_custom_summary)
        # Dois arquivos libx264: decoder e encoder com orcamento explicito, filtro automatico.
        self.assertEqual(len(recorded_commands), 4)
        for cmd in recorded_commands:
            self.assertNotIn("segment", cmd)
            self.assertNotIn("concat", cmd)
            if "libx264" in cmd:  # O lote também pode conter remux sem flags de vídeo.
                idx_i = cmd.index("-i")
                self.assertIn("-threads", cmd[:idx_i])
                self.assertNotIn("-filter_threads", cmd)
                self.assertIn("-threads:v", cmd[idx_i:])


if __name__ == "__main__":
    unittest.main()
