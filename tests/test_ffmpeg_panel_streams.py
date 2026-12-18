"""Testes próprios dos itens 2, 7, 8 e 9 no painel FFmpeg.

Cobrem:
- item 7: preservação do contêiner no corte rápido, aviso de remux e validação
  das faixas esperadas;
- item 8: avisos explícitos de descarte de faixas secundárias e preservação dos
  áudios extras no concat do giro paralelo;
- item 2: tags globais/capítulos da primeira origem nas junções e no giro
  paralelo, sem aplicar capítulos de um clipe à timeline de outro;
- item 9: tag hvc1 no reencode HEVC da junção.
"""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ffmpeg_tools_panel import (  # noqa: E402
    CUT_MODE_COPY,
    CUT_MODE_REENCODE,
    CUT_MODE_SMART,
    FfmpegToolsPanel,
    MediaProfile,
    VideoAcceleration,
)


def media(**changes):
    values = dict(
        duration=6.0, has_audio=True, width=320, height=180, fps="25",
        video_bitrate="1M", audio_bitrate="128k", audio_rate=48000,
        audio_channels=2, audio_layout="stereo", has_video=True, rotation=0,
        audio_codec="aac", video_codec="h264", pix_fmt="yuv420p",
        timebase="1/12800", sar="1:1",
    )
    values.update(changes)
    return MediaProfile(**values)


class Var:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class _RootStub:
    def __init__(self):
        self.after_calls = []

    def after(self, delay, callback=None):
        self.after_calls.append((delay, callback))
        return "after-id"


def cut_panel(directory: Path, source: Path, profile: MediaProfile, mode: str,
              stream_policy: str = "Vídeo e áudio"):
    panel = object.__new__(FfmpegToolsPanel)
    panel.cut_input = source
    panel.output_dir = directory
    panel.cancel_event = threading.Event()
    panel.cut_start_var = Var("0")
    panel.cut_end_var = Var(str(min(profile.duration, 5.0)))
    panel.cut_mode_var = Var(mode)
    panel.cut_stream_policy_var = Var(stream_policy)
    panel.cut_audio_policy_var = Var("Precisão máxima (AAC)")
    panel.worker_options = {
        "cut_mode": mode,
        "cut_start": "0",
        "cut_end": str(min(profile.duration, 5.0)),
        "cut_stream_policy": stream_policy,
        "cut_audio_policy": "Precisão máxima (AAC)",
    }
    panel._seconds = lambda value, *_args: float(value) if value not in ("", None) else None
    panel._probe_media = lambda _path: profile
    panel._ffmpeg = lambda: Path("ffmpeg.exe")
    panel._fmt_seconds = FfmpegToolsPanel._fmt_seconds
    panel._append_log = MagicMock()
    panel._execute = MagicMock()
    panel._cut_video_smartcut = MagicMock()
    panel._cut_video_precise = MagicMock()
    panel._worker_crop = lambda _key: None
    panel._extract_keyframes = lambda _path: []
    panel._get_ffprobe = lambda: None
    return panel


class FastCutContainerTests(unittest.TestCase):
    def test_fast_cut_preserves_original_container_matrix(self):
        cases = (
            (".mkv", media()),
            (".avi", media()),
            (".ts", media()),
            (".flv", media()),
            (".mpg", media(video_codec="mpeg2video", audio_codec="mp2")),
            (".webm", media(video_codec="vp9", audio_codec="opus")),
        )
        for suffix, profile in cases:
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / f"origem{suffix}"
                source.write_bytes(b"x")
                panel = cut_panel(Path(directory), source, profile, CUT_MODE_COPY)
                panel._cut_worker()
                command = panel._execute.call_args[0][0]
                self.assertEqual(Path(command[-1]).suffix.lower(), suffix)
                self.assertFalse(
                    any("remux" in str(call) for call in panel._append_log.call_args_list),
                    panel._append_log.call_args_list,
                )

    def test_webm_incompatible_or_unknown_container_falls_back_with_remux_warning(self):
        cases = (
            (".webm", media(video_codec="h264", audio_codec="aac"), ".mp4", "WebM"),
            (".divx", media(), ".mp4", "matriz"),
        )
        for suffix, profile, expected, marker in cases:
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / f"origem{suffix}"
                source.write_bytes(b"x")
                panel = cut_panel(Path(directory), source, profile, CUT_MODE_COPY)
                panel._cut_worker()
                command = panel._execute.call_args[0][0]
                self.assertEqual(Path(command[-1]).suffix.lower(), expected)
                logs = " ".join(str(call) for call in panel._append_log.call_args_list)
                self.assertIn("remux", logs.lower())
                self.assertIn(marker, logs)

    def test_fast_cut_normal_mode_logs_only_secondary_drops(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "origem.mkv"
            source.write_bytes(b"x")
            profile = media(
                audio_streams=2, subtitle_streams=1, data_streams=1, attachment_streams=1,
            )
            panel = cut_panel(Path(directory), source, profile, CUT_MODE_COPY)
            panel._cut_worker()
            logs = " ".join(str(call) for call in panel._append_log.call_args_list)
            self.assertIn("legenda", logs)
            self.assertIn("dados", logs)
            self.assertIn("anexo", logs)
            self.assertNotIn("áudio extra", logs)


class FastCutValidationTests(unittest.TestCase):
    @staticmethod
    def validation_panel(profile: MediaProfile, probe_info: dict):
        panel = object.__new__(FfmpegToolsPanel)
        panel.cancel_event = threading.Event()
        panel._append_log = MagicMock()
        panel.root = _RootStub()
        panel._get_ffprobe = lambda: Path("ffprobe.exe")
        panel._smart_join_probe = lambda _path: probe_info
        return panel

    def test_all_expected_audio_tracks_are_validated(self):
        profile = media(audio_streams=2)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "saida.mp4"
            output.write_bytes(b"x")
            panel = self.validation_panel(profile, {
                "streams": [
                    {"codec_type": "video"},
                    {"codec_type": "audio"},
                    {"codec_type": "audio"},
                    {"codec_type": "data"},
                ],
            })
            panel._validate_fast_cut_output(output, profile, preserve_all_streams=False)
        panel._append_log.assert_not_called()
        self.assertEqual(panel.root.after_calls, [])

    def test_missing_audio_track_warns_but_does_not_raise(self):
        profile = media(audio_streams=2)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "saida.mp4"
            output.write_bytes(b"x")
            panel = self.validation_panel(profile, {
                "streams": [{"codec_type": "video"}, {"codec_type": "audio"}],
            })
            panel._validate_fast_cut_output(output, profile, preserve_all_streams=False)
        logs = " ".join(str(call) for call in panel._append_log.call_args_list)
        self.assertIn("Corte rápido", logs)
        self.assertIn("esperado", logs)
        self.assertIn("obtido", logs)
        self.assertEqual(len(panel.root.after_calls), 1)

    def test_preserve_all_validates_secondary_tracks(self):
        profile = media(
            audio_streams=1, subtitle_streams=1, data_streams=1, attachment_streams=1,
        )
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "saida.mkv"
            output.write_bytes(b"x")
            complete = {
                "streams": [
                    {"codec_type": "video"},
                    {"codec_type": "audio"},
                    {"codec_type": "subtitle"},
                    {"codec_type": "data"},
                    {"codec_type": "attachment"},
                    {"codec_type": "data"},  # trilha de capítulo gerada pelo muxer
                ],
            }
            panel = self.validation_panel(profile, complete)
            panel._validate_fast_cut_output(output, profile, preserve_all_streams=True)
            panel._append_log.assert_not_called()

            incomplete = self.validation_panel(profile, {
                "streams": [
                    {"codec_type": "video"},
                    {"codec_type": "audio"},
                    {"codec_type": "data"},
                    {"codec_type": "attachment"},
                ],
            })
            incomplete._validate_fast_cut_output(output, profile, preserve_all_streams=True)
        logs = " ".join(str(call) for call in incomplete._append_log.call_args_list)
        self.assertIn("Corte rápido", logs)
        self.assertEqual(len(incomplete.root.after_calls), 1)


class SecondaryStreamWarningTests(unittest.TestCase):
    def test_message_mentions_only_lost_tracks(self):
        panel = object.__new__(FfmpegToolsPanel)
        profile = media(
            audio_streams=3, subtitle_streams=1, data_streams=2, attachment_streams=1,
        )
        with_audio = panel._secondary_stream_drop_message(
            profile, drop_audio=True, label="entrada.mkv",
        )
        self.assertIn("2 faixa(s) de áudio extra", with_audio)
        self.assertIn("1 legenda(s)", with_audio)
        self.assertIn("2 stream(s) de dados", with_audio)
        self.assertIn("1 anexo(s)", with_audio)
        without_audio = panel._secondary_stream_drop_message(profile, drop_audio=False)
        self.assertNotIn("áudio extra", without_audio)
        self.assertIsNone(panel._secondary_stream_drop_message(
            media(audio_streams=1), drop_audio=True,
        ))

    def test_rotate_reencode_warns_secondary_discard_not_extra_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "entrada.mp4"
            source.write_bytes(b"x")
            panel = object.__new__(FfmpegToolsPanel)
            panel.rotate_degrees_var = Var("90")
            panel.rotate_metadata_var = Var(False)
            panel.rotate_hflip_var = Var(False)
            panel.rotate_vflip_var = Var(False)
            panel.rotate_start_var = Var("0")
            panel.rotate_end_var = Var("6")
            panel.rotate_parallel_var = Var(False)
            panel.rotate_segments_var = Var("")
            panel.rotate_input = source
            panel._probe_media = lambda _path: media(
                audio_streams=2, subtitle_streams=1, data_streams=1, attachment_streams=1,
            )
            panel.output_dir = Path(directory)
            panel._append_log = MagicMock()
            panel._ffmpeg = lambda: Path("ffmpeg.exe")
            panel._fmt_seconds = FfmpegToolsPanel._fmt_seconds
            panel._execute_video = MagicMock()
            panel._filter_for_profile = FfmpegToolsPanel._filter_for_profile.__get__(panel, FfmpegToolsPanel)
            panel._rotate_audio_args = lambda _media: ["-c:a", "copy"]
            panel._video_args = lambda *_args, **_kwargs: ["-c:v", "libx264"]
            panel.cancel_event = threading.Event()
            panel._worker_value = lambda name, variable: variable.get()
            panel._rotate_worker()
            logs = " ".join(str(call) for call in panel._append_log.call_args_list)
            self.assertIn("legenda", logs)
            self.assertIn("dados", logs)
            self.assertIn("anexo", logs)
            self.assertNotIn("áudio extra", logs)

    def test_smartcut_preflight_warns_secondary_discard_only(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "origem.mkv"
            source.write_bytes(b"x")
            profile = media(
                audio_streams=2, subtitle_streams=1, data_streams=1, attachment_streams=1,
            )
            panel = cut_panel(Path(directory), source, profile, CUT_MODE_SMART)
            panel._cut_worker()
            logs = " ".join(str(call) for call in panel._append_log.call_args_list)
            self.assertIn("legenda", logs)
            self.assertIn("dados", logs)
            self.assertIn("anexo", logs)
            self.assertNotIn("áudio extra", logs)


class ChapterAndTagMappingTests(unittest.TestCase):
    @staticmethod
    def join_panel(directory: Path, inputs, profiles, options):
        panel = object.__new__(FfmpegToolsPanel)
        panel.join_inputs = list(inputs)
        panel.output_dir = directory
        panel.cancel_event = threading.Event()
        panel._probe_media = lambda path: profiles[path]
        panel._ffmpeg = lambda: Path("ffmpeg.exe")
        panel._fmt_seconds = FfmpegToolsPanel._fmt_seconds
        panel._concat_escape = FfmpegToolsPanel._concat_escape
        panel._append_log = MagicMock()
        panel._execute = MagicMock()
        panel._execute_video = MagicMock()
        panel._get_ffprobe = lambda: None
        panel.worker_options = options
        panel.join_reencode_var = Var(options["join_reencode"])
        panel.join_smart_var = Var(options["join_smart"])
        panel.join_seconds_var = Var(options["join_seconds"])
        panel.join_transition_var = Var(options["join_transition"])
        panel.join_profile_var = Var(options["join_profile"])
        panel.join_stream_policy_var = Var(options["join_stream_policy"])
        panel.join_audio_policy_var = Var(options["join_audio_policy"])
        panel._video_args = lambda *_args, **_kwargs: ["-c:v", "libx264"]
        panel._audio_normalize_filter = FfmpegToolsPanel._audio_normalize_filter.__get__(panel, FfmpegToolsPanel)
        panel._video_normalize_filter = FfmpegToolsPanel._video_normalize_filter.__get__(panel, FfmpegToolsPanel)
        panel._join_rotation_question = lambda *a, **k: None
        return panel

    def _inputs(self, directory: Path, count=2):
        paths = []
        for index in range(count):
            path = Path(directory) / f"cli{index}.mp4"
            path.write_bytes(b"x")
            paths.append(path)
        return paths

    def test_direct_join_maps_tags_and_first_chapters_without_mixing_clips(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs = self._inputs(Path(directory))
            profiles = {path: media() for path in inputs}
            options = {
                "join_reencode": False, "join_smart": False, "join_seconds": "0",
                "join_transition": "Sem transição", "join_profile": "Primeiro clipe",
                "join_stream_policy": "Primeira faixa (MP4)",
                "join_audio_policy": "Preservar áudio e preencher silêncio",
            }
            panel = self.join_panel(Path(directory), inputs, profiles, options)
            panel._join_worker()
            command = panel._execute.call_args[0][0]
            self.assertIn("-i", command)
            self.assertIn(str(inputs[0]), command)
            self.assertEqual(command[command.index("-map_metadata") + 1], "1")
            self.assertEqual(command[command.index("-map_chapters") + 1], "1")
            logs = " ".join(str(call) for call in panel._append_log.call_args_list)
            self.assertIn("primeira origem", logs)
            self.assertIn("demais", logs)

    def test_join_reencode_disables_chapters_when_transition_changes_first_timeline(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs = self._inputs(Path(directory))
            profiles = {path: media(video_codec="hevc") for path in inputs}
            options = {
                "join_reencode": True, "join_smart": False, "join_seconds": "0.5",
                "join_transition": "Dissolver", "join_profile": "Primeiro clipe",
                "join_stream_policy": "Primeira faixa (MP4)",
                "join_audio_policy": "Preservar áudio e preencher silêncio",
            }
            panel = self.join_panel(Path(directory), inputs, profiles, options)
            captured = []
            panel._execute_video = lambda _label, builder, **_kwargs: captured.append(
                builder(VideoAcceleration("cpu", "CPU (HEVC)", "libx265"))
            )
            panel._join_worker()
            command = captured[0]
            self.assertEqual(command[command.index("-map_metadata") + 1], "0")
            self.assertEqual(command[command.index("-map_chapters") + 1], "-1")
            self.assertEqual(command[command.index("-tag:v") + 1], "hvc1")
            logs = " ".join(str(call) for call in panel._append_log.call_args_list)
            self.assertIn("Capítulos", logs)
            self.assertIn("não são preservados", logs)

    def test_join_reencode_without_timeline_change_keeps_first_chapters(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs = self._inputs(Path(directory))
            profiles = {path: media(video_codec="h264") for path in inputs}
            options = {
                "join_reencode": True, "join_smart": False, "join_seconds": "0",
                "join_transition": "Sem transição", "join_profile": "Primeiro clipe",
                "join_stream_policy": "Primeira faixa (MP4)",
                "join_audio_policy": "Preservar áudio e preencher silêncio",
            }
            panel = self.join_panel(Path(directory), inputs, profiles, options)
            captured = []
            panel._execute_video = lambda _label, builder, **_kwargs: captured.append(
                builder(VideoAcceleration("cpu", "CPU", "libx264"))
            )
            panel._join_worker()
            command = captured[0]
            self.assertEqual(command[command.index("-map_metadata") + 1], "0")
            self.assertEqual(command[command.index("-map_chapters") + 1], "0")
            self.assertNotIn("-tag:v", command)

    def test_smart_join_concat_maps_first_metadata_and_selected_chapters(self):
        panel = object.__new__(FfmpegToolsPanel)
        panel._ffmpeg = lambda: Path("ffmpeg.exe")
        panel._fmt_seconds = FfmpegToolsPanel._fmt_seconds
        panel._concat_escape = FfmpegToolsPanel._concat_escape
        panel._smart_join_audio_window_filter = (
            FfmpegToolsPanel._smart_join_audio_window_filter.__get__(panel, FfmpegToolsPanel)
        )
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            manifest = base / "manifest.txt"
            pieces = [base / "p0.ts", base / "p1.ts"]
            paths = [base / "a.mp4", base / "b.mp4"]
            target = {
                "width": 320, "height": 180, "fps": "25", "rotation": 0,
                "codec_family": "h264", "sar": "1:1", "audio_rate": 48000,
                "audio_channels": 2, "audio_layout": "stereo", "audio_bitrate": "128k",
            }
            command = panel._smart_join_concat_arguments(
                pieces, base / "out.mp4", target, True, manifest,
                durations=[2.0, 2.0], paths=paths, medias=[media(), media()],
                transition_seconds=0.0,
            )
            self.assertEqual(command[command.index("-map_metadata") + 1], "3")
            self.assertEqual(command[command.index("-map_chapters") + 1], "3")
            self.assertEqual(command.count(str(paths[0])), 2)

            command = panel._smart_join_concat_arguments(
                pieces, base / "out.mp4", target, True, manifest,
                durations=[2.0, 2.0], paths=paths, medias=[media(), media()],
                transition_seconds=0.5,
            )
            self.assertEqual(command[command.index("-map_metadata") + 1], "3")
            self.assertEqual(command[command.index("-map_chapters") + 1], "-1")

    def test_join_reencode_uses_encoder_tag_not_source_codec_on_remux(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs = self._inputs(Path(directory))
            profiles = {
                path: media(video_codec="hevc", rotation=90) for path in inputs
            }
            options = {
                "join_reencode": True, "join_smart": False, "join_seconds": "0.5",
                "join_transition": "Dissolver", "join_profile": "Primeiro clipe",
                "join_stream_policy": "Primeira faixa (MP4)",
                "join_audio_policy": "Preservar áudio e preencher silêncio",
                "join_orientation_mode": "preserve",
                "join_orientation_reference": str(inputs[0]),
            }
            panel = self.join_panel(Path(directory), inputs, profiles, options)
            captured = []
            panel._execute_video = lambda _label, builder, **_kwargs: captured.append(
                builder(VideoAcceleration("cpu", "CPU (H.264)", "libx264"))
            )
            panel._join_worker()
            build_command = captured[0]
            self.assertNotIn("-tag:v", build_command)
            remux_command = panel._execute.call_args[0][0]
            self.assertIn("-c", remux_command)
            self.assertEqual(remux_command[remux_command.index("-c") + 1], "copy")
            self.assertNotIn("-tag:v", remux_command)

    def test_smart_join_worker_warns_extra_audio_and_secondary_loss(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs = self._inputs(Path(directory))
            profiles = {
                path: media(
                    audio_streams=2, subtitle_streams=1, data_streams=1,
                    attachment_streams=1,
                ) for path in inputs
            }
            options = {
                "join_reencode": False, "join_smart": True, "join_seconds": "0.5",
                "join_transition": "Dissolver", "join_profile": "Primeiro clipe",
                "join_stream_policy": "Primeira faixa (MP4)",
                "join_audio_policy": "Preservar áudio e preencher silêncio",
            }
            panel = self.join_panel(Path(directory), inputs, profiles, options)
            panel._smart_join_execute = MagicMock()
            panel._join_worker()
            panel._smart_join_execute.assert_called_once()
            logs = " ".join(str(call) for call in panel._append_log.call_args_list)
            self.assertIn("áudio extra", logs)
            self.assertIn("legenda", logs)
            self.assertIn("dados", logs)
            self.assertIn("anexo", logs)
            self.assertIn("Capítulos", logs)


class VisibleSummaryTests(unittest.TestCase):
    @staticmethod
    def panel(**attrs):
        panel = object.__new__(FfmpegToolsPanel)
        for name, value in attrs.items():
            setattr(panel, name, value)
        return panel

    def test_cut_summary_shows_secondary_loss_before_running(self):
        profile = media(
            audio_streams=2, subtitle_streams=1, data_streams=1, attachment_streams=1,
        )
        panel = self.panel(
            cut_media_profile=profile,
            cut_input=Path("entrada.mkv"),
            cut_mode_var=Var(CUT_MODE_COPY),
            cut_stream_policy_var=Var("Vídeo e áudio"),
        )
        summary = panel._cut_stream_summary()
        self.assertIn("legenda", summary)
        self.assertIn("dados", summary)
        self.assertIn("anexo", summary)
        self.assertNotIn("áudio extra", summary)
        panel.cut_stream_policy_var = Var("Todos os streams (somente modo rápido)")
        self.assertEqual(panel._cut_stream_summary(), "")

    def test_cut_summary_shows_remux_for_incompatible_container(self):
        panel = self.panel(
            cut_media_profile=media(video_codec="h264", audio_codec="aac"),
            cut_input=Path("entrada.webm"),
            cut_mode_var=Var(CUT_MODE_COPY),
            cut_stream_policy_var=Var("Vídeo e áudio"),
        )
        summary = panel._cut_stream_summary()
        self.assertIn("remuxando para .mp4", summary)
        self.assertIn("WebM", summary)

    def test_rotate_summary_only_warns_when_reencode_filters_apply(self):
        profile = media(audio_streams=2, subtitle_streams=1, data_streams=1, attachment_streams=1)
        panel = self.panel(
            rotate_media_profile=profile,
            rotate_degrees_var=Var("90"),
            rotate_metadata_var=Var(False),
            rotate_hflip_var=Var(False),
            rotate_vflip_var=Var(False),
            preview_selections={},
            rotate_preview=object(),
        )
        summary = panel._rotate_stream_summary()
        self.assertIn("legenda", summary)
        self.assertIn("dados", summary)
        self.assertIn("anexo", summary)
        self.assertNotIn("áudio extra", summary)
        panel.rotate_metadata_var = Var(True)
        self.assertEqual(panel._rotate_stream_summary(), "")
        panel.rotate_metadata_var = Var(False)
        panel.rotate_degrees_var = Var("0")
        self.assertEqual(panel._rotate_stream_summary(), "")

    def test_join_summary_shows_drops_and_chapter_limitation(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs = [Path(directory) / "a.mp4", Path(directory) / "b.mp4"]
            profiles = {
                path: media(
                    audio_streams=2, subtitle_streams=1, data_streams=1,
                    attachment_streams=1,
                )
                for path in inputs
            }
            panel = self.panel(
                join_inputs=inputs,
                join_media_profiles=profiles,
                join_reencode_var=Var(True),
                join_smart_var=Var(False),
                join_seconds_var=Var("0.5"),
                join_transition_var=Var("Dissolver"),
                join_stream_policy_var=Var("Primeira faixa (MP4)"),
                join_audio_policy_var=Var("Preservar áudio e preencher silêncio"),
            )
            summary = panel._join_stream_summary()
            self.assertIn("a.mp4: descarta:", summary)
            self.assertIn("áudio extra", summary)
            self.assertIn("legenda", summary)
            self.assertIn("dados", summary)
            self.assertIn("anexo", summary)
            self.assertIn("Capítulos: não preservados", summary)

            panel.join_reencode_var = Var(False)
            panel.join_smart_var = Var(False)
            panel.join_seconds_var = Var("0")
            panel.join_stream_policy_var = Var("Todas as faixas (MKV, sem transição)")
            panel.join_reencode_var = Var(False)
            summary = panel._join_stream_summary()
            self.assertNotIn("descarta:", summary)
            self.assertIn("Capítulos: somente os da primeira origem.", summary)

    def test_controls_write_summary_to_visible_hint_var(self):
        profile = media(subtitle_streams=1, data_streams=1, attachment_streams=1)
        hint = MagicMock()
        panel = self.panel(
            cut_media_profile=profile,
            cut_input=Path("entrada.mkv"),
            cut_mode_var=Var(CUT_MODE_COPY),
            cut_stream_policy_var=Var("Vídeo e áudio"),
            cut_audio_hint_var=MagicMock(),
            cut_stream_hint_var=hint,
            cut_audio_policy_combo=MagicMock(),
            cut_stream_policy_combo=MagicMock(),
            running=False,
            _refresh_encoder_control_state=MagicMock(),
            _refresh_effective_encoder_label=MagicMock(),
        )
        panel._update_cut_controls()
        hint.set.assert_called_once()
        self.assertIn("legenda", hint.set.call_args[0][0])


class RotateParallelConcatTests(unittest.TestCase):
    def test_final_concat_preserves_all_audio_and_restores_source_metadata(self):
        panel = object.__new__(FfmpegToolsPanel)
        panel._ffmpeg = lambda: Path("ffmpeg.exe")
        command = panel._rotate_parallel_concat_command(
            Path("partes.txt"), Path("origem.mp4"), Path("saida.mp4"),
        )
        self.assertEqual(command[command.index("-map") + 1], "0:v:0")
        self.assertEqual(command[command.index("-map", command.index("-map") + 1) + 1], "0:a?")
        self.assertEqual(command[command.index("-i") + 1], "partes.txt")
        second_input = command.index("-i", command.index("-i") + 1)
        self.assertEqual(command[second_input + 1], "origem.mp4")
        self.assertEqual(command[command.index("-map_metadata") + 1], "1")
        self.assertEqual(command[command.index("-map_chapters") + 1], "1")


if __name__ == "__main__":
    unittest.main()
