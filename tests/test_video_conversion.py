"""Testes unitarios das regras puras de Converter Videos (paridade Android + adaptacao Windows)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import video_conversion as vc  # noqa: E402
from video_encoders import (  # noqa: E402
    CATALOG,
    ENCODER_ADVANCED_AUTO,
    ENCODER_PATH_CPU,
    ENCODER_PATH_GPU,
    EncoderOption,
)


def _caps(
    *encoders: str,
    aac: bool = True,
    path: str = ENCODER_PATH_GPU,
    advanced: str = ENCODER_ADVANCED_AUTO,
    short_job_seconds: float = 3.0,
) -> vc.EncoderCaps:
    wanted = set(encoders)
    opts = tuple(opt for opt in CATALOG if opt.encoder in wanted)
    return vc.EncoderCaps(
        options=opts,
        aac=aac,
        encoder_path=path,
        encoder_advanced=advanced,
        short_job_seconds=short_job_seconds,
    )


def _has_pair(args: list[str], flag: str, value: str) -> bool:
    return any(args[i] == flag and args[i + 1] == value for i in range(len(args) - 1))


class VideoConversionRulesTests(unittest.TestCase):
    def setUp(self):
        self.source = vc.VideoMeta(
            width=720, height=576, video_index=2, video_codec="h264",
            audio_index=3, audio_codec="aac", duration_ms=10_000, size_bytes=2_000_000,
            video_bps=1_500_000, audio_bps=96_000, fps=29.97, sar=16.0 / 15.0, rotation=90,
        )
        self.hd60 = vc.VideoMeta(
            width=1920, height=1080, video_index=0, video_codec="h264",
            audio_index=1, audio_codec="aac", duration_ms=60_000, size_bytes=60_000_000,
            video_bps=8_000_000, audio_bps=128_000, fps=60.0,
        )

    def test_validate_faststart_requires_moov_before_mdat(self):
        def box(kind: bytes, payload: bytes = b"") -> bytes:
            return (8 + len(payload)).to_bytes(4, "big") + kind + payload

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            fast = root / "fast.mp4"
            fast.write_bytes(box(b"ftyp", b"isom\x00\x00\x02\x00") + box(b"moov", b"meta") + box(b"mdat", b"data"))
            vc.validate_faststart(fast)

            slow = root / "slow.mp4"
            slow.write_bytes(box(b"ftyp") + box(b"mdat", b"data") + box(b"moov", b"meta"))
            with self.assertRaisesRegex(RuntimeError, "moov|faststart"):
                vc.validate_faststart(slow)

    def test_resolve_caps_prefers_windows_hw_with_cpu_fallback_and_respects_path(self):
        caps = _caps("h264_nvenc", "hevc_nvenc", "h264_qsv", "libx264", "libx265")
        self.assertEqual(caps.encoder(vc.Codec.H264, duration_s=10), "h264_nvenc")
        self.assertEqual(caps.fallback_encoder(vc.Codec.H264, duration_s=10), "libx264")
        self.assertEqual(caps.encoder(vc.Codec.HEVC, duration_s=10), "hevc_nvenc")
        self.assertEqual(caps.fallback_encoder(vc.Codec.HEVC, duration_s=10), "libx265")

        cpu_retry = caps.with_cpu_fallback(vc.Codec.H264)
        self.assertIsNotNone(cpu_retry)
        self.assertEqual(cpu_retry.encoder(vc.Codec.H264, duration_s=10), "libx264")
        self.assertIsNone(cpu_retry.fallback_encoder(vc.Codec.H264, duration_s=10))

        # Selecionar QSV explicitamente no Avancado
        qsv_forced = _caps("h264_nvenc", "h264_qsv", "libx264", advanced="qsv")
        self.assertEqual(qsv_forced.encoder(vc.Codec.H264, duration_s=10), "h264_qsv")

        # Modo CPU nunca seleciona GPU
        cpu_mode = _caps("h264_nvenc", "hevc_nvenc", "libx264", "libx265", path=ENCODER_PATH_CPU)
        self.assertEqual(cpu_mode.encoder(vc.Codec.H264, duration_s=60), "libx264")
        self.assertEqual(cpu_mode.encoder(vc.Codec.HEVC, duration_s=60), "libx265")

        # Guarda NVENC para dimensao abaixo do minimo (ex.: 128x128) cai para CPU
        tiny_choice = caps.resolve_choice(vc.Codec.H264, duration_s=10, width=128, height=128)
        self.assertIsNotNone(tiny_choice)
        self.assertEqual(tiny_choice.option.encoder, "libx264")
        self.assertIn("NVENC", tiny_choice.reason)

        # Sem CPU de reserva, NVENC abaixo de 160 px nao pode ser escolhido em silencio
        nvenc_only = _caps("h264_nvenc")
        self.assertIsNone(nvenc_only.resolve_choice(vc.Codec.H264, duration_s=10, width=128, height=128))

    def test_tiny_nvenc_only_falls_back_to_copy_or_errors_on_reencode(self):
        tiny = replace(self.hd60, width=128, height=128, video_codec="h264")
        nvenc_only = _caps("h264_nvenc")
        self.assertTrue(vc.copies_video(tiny, vc.build_preset(tiny, nvenc_only, vc.Preset.CURRENT)))
        self.assertTrue(vc.copies_video(tiny, vc.build_preset(tiny, nvenc_only, vc.Preset.BALANCED)))

        cfg = vc.ConversionConfig(codec=vc.Codec.H264, fps=24, audio=vc.AudioMode.NONE)
        with self.assertRaisesRegex(ValueError, "Recodifica"):
            vc.conversion_arguments(tiny, nvenc_only, cfg, "in.mp4", "out.mp4")
        mixed = _caps("h264_nvenc", "libx264")
        args = vc.conversion_arguments(tiny, mixed, cfg, "in.mp4", "out.mp4")
        self.assertTrue(_has_pair(args, "-c:v", "libx264"))

    def test_batch_adaptation_and_plan_follow_item_dimensions_and_duration(self):
        tiny = replace(self.hd60, width=128, height=128)
        nvenc_only = _caps("h264_nvenc")
        shared = vc.ConversionConfig(codec=vc.Codec.H264, fps=30, audio=vc.AudioMode.NONE)
        adapted, notes = vc.adapt_config_for_video(tiny, nvenc_only, shared)
        self.assertTrue(vc.copies_video(tiny, adapted))
        self.assertIn("cópia direta (sem encoder)", notes)
        batch_tiny = vc.plan_batch([tiny], nvenc_only, shared)
        self.assertTrue(batch_tiny.items[0].is_copy)
        self.assertEqual(batch_tiny.items[0].encoder_name, "copy")

        short = replace(self.hd60, duration_ms=2_000)
        long = replace(self.hd60, duration_ms=10_000)
        caps = _caps("h264_nvenc", "libx264")
        batch = vc.plan_batch([short, long], caps, shared)
        self.assertEqual([item.encoder_name for item in batch.items], ["libx264", "h264_nvenc"])

    def test_presets_never_select_hevc_automatically_while_advanced_offers_hevc(self):
        full_caps = _caps("h264_nvenc", "hevc_nvenc", "libx264", "libx265")
        for preset in vc.Preset:
            self.assertEqual(vc.build_preset(self.hd60, full_caps, preset).codec, vc.Codec.H264)
            hevc_src = replace(self.hd60, video_codec="hevc")
            self.assertEqual(vc.build_preset(hevc_src, full_caps, preset).codec, vc.Codec.H264)
        self.assertEqual(vc.codecs(self.hd60, full_caps), [vc.Codec.H264, vc.Codec.HEVC])

        # Mesmo sem encoder H.264, um video H.264 nao troca automaticamente para HEVC.
        hevc_only = _caps("hevc_nvenc")
        for preset in vc.Preset:
            cfg = vc.build_preset(self.hd60, hevc_only, preset)
            self.assertEqual(cfg.codec, vc.Codec.H264)
            self.assertTrue(vc.copies_video(self.hd60, cfg))
        self.assertIn(vc.Codec.HEVC, vc.codecs(self.hd60, hevc_only))

    def test_current_preset_preserves_resolution_fps_and_aac_with_non_aac_fallback(self):
        caps = _caps("h264_nvenc", "hevc_nvenc", "libx264")
        current = vc.build_preset(self.hd60, caps, vc.Preset.CURRENT)
        self.assertEqual(current.codec, vc.Codec.H264)
        self.assertIsNone(current.short_edge)
        self.assertIsNone(current.fps)
        self.assertIsNone(current.video_bps)
        self.assertEqual(current.audio, vc.AudioMode.COPY)
        self.assertTrue(vc.copies_video(self.hd60, current))

        opus_src = replace(self.hd60, audio_codec="opus")
        self.assertEqual(vc.build_preset(opus_src, caps, vc.Preset.CURRENT).audio, vc.AudioMode.AAC128)

        silent = replace(self.hd60, audio_index=None, audio_codec=None, audio_bps=None)
        self.assertEqual(vc.build_preset(silent, caps, vc.Preset.CURRENT).audio, vc.AudioMode.NONE)

    def test_changing_fps_resolution_or_codec_updates_bitrate_and_size_monotonically(self):
        caps = _caps("h264_nvenc", "hevc_nvenc", "libx264", "libx265")
        base = vc.build_preset(self.hd60, caps, vc.Preset.CURRENT)
        base_est = vc.estimate(self.hd60, base, caps)

        e30 = vc.estimate(self.hd60, replace(base, fps=30), caps)
        e24 = vc.estimate(self.hd60, replace(base, fps=24), caps)
        e15 = vc.estimate(self.hd60, replace(base, fps=15), caps)
        self.assertLess(e30.video_bps, base_est.video_bps)
        self.assertLess(e24.video_bps, e30.video_bps)
        self.assertLess(e15.video_bps, e24.video_bps)
        self.assertLess(e30.bytes, base_est.bytes)
        self.assertLess(e24.bytes, e30.bytes)
        self.assertLess(e15.bytes, e24.bytes)

        low_base = vc.build_preset(self.source, caps, vc.Preset.CURRENT)
        low_24 = vc.estimate(self.source, replace(low_base, fps=24), caps)
        low_15 = vc.estimate(self.source, replace(low_base, fps=15), caps)
        self.assertLess(low_24.bytes, vc.estimate(self.source, low_base, caps).bytes)
        self.assertLess(low_15.bytes, low_24.bytes)

        res720 = vc.estimate(self.hd60, replace(base, short_edge=720), caps)
        res480 = vc.estimate(self.hd60, replace(base, short_edge=480), caps)
        self.assertLess(res720.bytes, base_est.bytes)
        self.assertLess(res480.bytes, res720.bytes)

        hevc_same = vc.estimate(self.hd60, replace(base, codec=vc.Codec.HEVC), caps)
        self.assertLess(hevc_same.video_bps, base_est.video_bps)
        self.assertLess(hevc_same.bytes, base_est.bytes)

    def test_shortcuts_reduce_size_progressively_and_use_automatic_bitrate(self):
        caps = _caps("h264_nvenc", "hevc_nvenc", "libx264")
        current = vc.build_preset(self.hd60, caps, vc.Preset.CURRENT)
        balanced = vc.build_preset(self.hd60, caps, vc.Preset.BALANCED)
        share = vc.build_preset(self.hd60, caps, vc.Preset.SHARE)
        maximum = vc.build_preset(self.hd60, caps, vc.Preset.MAXIMUM)

        for cfg in (current, balanced, share, maximum):
            self.assertIsNone(cfg.video_bps)
            self.assertEqual(cfg.codec, vc.Codec.H264)
        self.assertEqual((balanced.short_edge, balanced.fps, balanced.audio), (720, 30, vc.AudioMode.COPY))
        self.assertEqual((share.short_edge, share.fps, share.audio), (480, 24, vc.AudioMode.COPY))
        self.assertEqual((maximum.short_edge, maximum.fps, maximum.audio), (240, 15, vc.AudioMode.AAC96))

        sizes = [vc.estimate(self.hd60, cfg, caps).bytes for cfg in (current, balanced, share, maximum)]
        self.assertTrue(sizes[0] > sizes[1] > sizes[2] > sizes[3], sizes)

    def test_arguments_for_remux_and_windows_hw_sw_encoders(self):
        caps_nvenc = _caps("h264_nvenc", "hevc_nvenc", "libx264", "libx265")
        base_cfg = vc.ConversionConfig(codec=vc.Codec.H264, audio=vc.AudioMode.COPY)

        remux = vc.conversion_arguments(self.source, caps_nvenc, base_cfg, "input video.mkv", "output.mp4")
        self.assertTrue(_has_pair(remux, "-i", "input video.mkv"))
        self.assertTrue(_has_pair(remux, "-map", "0:2"))
        self.assertTrue(_has_pair(remux, "-map", "0:3"))
        self.assertTrue(_has_pair(remux, "-c:v", "copy"))
        self.assertTrue(_has_pair(remux, "-c:a", "copy"))
        self.assertNotIn("-vf", remux)

        # NVENC HEVC com redimensionamento mantendo orientacao retrato (rot=90, SAR 16:15)
        nvenc_hevc = vc.conversion_arguments(
            self.source, caps_nvenc,
            replace(base_cfg, codec=vc.Codec.HEVC, short_edge=480, audio=vc.AudioMode.NONE, speed=vc.Speed.SLOW),
            "in.mkv", "out.mp4",
        )
        self.assertTrue(_has_pair(nvenc_hevc, "-c:v", "hevc_nvenc"))
        self.assertTrue(_has_pair(nvenc_hevc, "-preset", "p6"))
        self.assertTrue(_has_pair(nvenc_hevc, "-rc", "vbr"))
        self.assertTrue(_has_pair(nvenc_hevc, "-vf", "scale=480:640,setsar=1"))
        self.assertTrue(_has_pair(nvenc_hevc, "-fps_mode", "passthrough"))
        self.assertTrue(_has_pair(nvenc_hevc, "-tag:v", "hvc1"))
        self.assertIn("-an", nvenc_hevc)

        # QSV usa -pix_fmt nv12
        caps_qsv = _caps("h264_qsv", "libx264")
        qsv_args = vc.conversion_arguments(self.source, caps_qsv, replace(base_cfg, fps=24), "in.mkv", "out.mp4")
        self.assertTrue(_has_pair(qsv_args, "-c:v", "h264_qsv"))
        self.assertTrue(_has_pair(qsv_args, "-pix_fmt", "nv12"))

        # AMF usa -quality e -rc vbr_peak
        caps_amf = _caps("h264_amf", "libx264")
        amf_args = vc.conversion_arguments(
            self.source, caps_amf, replace(base_cfg, fps=24, speed=vc.Speed.FAST), "in.mkv", "out.mp4",
        )
        self.assertTrue(_has_pair(amf_args, "-c:v", "h264_amf"))
        self.assertTrue(_has_pair(amf_args, "-quality", "speed"))
        self.assertTrue(_has_pair(amf_args, "-rc", "vbr_peak"))

        # CPU fallback usa libx264 + -preset medium
        cpu_caps = caps_nvenc.with_cpu_fallback(vc.Codec.H264)
        cpu_args = vc.conversion_arguments(
            self.source, cpu_caps, replace(base_cfg, fps=24, audio=vc.AudioMode.AAC96), "in.mkv", "out.mp4",
        )
        self.assertTrue(_has_pair(cpu_args, "-c:v", "libx264"))
        self.assertTrue(_has_pair(cpu_args, "-preset", "medium"))
        self.assertTrue(_has_pair(cpu_args, "-vf", "fps=24"))
        self.assertTrue(_has_pair(cpu_args, "-b:a", "96000"))

        # Nao permite aumentar FPS fora do modo Custom
        with self.assertRaises(ValueError):
            vc.conversion_arguments(self.source, caps_nvenc, replace(base_cfg, fps=30), "in.mkv", "out.mp4")

    def test_unknown_bitrate_and_copy_only_fallback(self):
        caps = _caps("h264_nvenc", "libx264")
        unknown = replace(self.source, video_bps=None, total_bps=None, size_bytes=None, duration_ms=None)
        share = vc.build_preset(unknown, caps, vc.Preset.SHARE)
        rate = vc.effective_video_bps(unknown, share)
        self.assertIsNotNone(rate)
        self.assertGreaterEqual(rate, 64_000)
        args = vc.conversion_arguments(unknown, caps, share, "in.mkv", "out.mp4")
        self.assertTrue(_has_pair(args, "-b:v", str(rate)))
        self.assertIsNone(vc.estimate(unknown, share, caps).bytes)

        empty_caps = vc.EncoderCaps(options=(), aac=False)
        copy_only = vc.build_preset(self.source, empty_caps, vc.Preset.MAXIMUM)
        self.assertTrue(vc.copies_video(self.source, copy_only))
        self.assertEqual(vc.audio_options(replace(self.source, audio_codec="opus"), empty_caps), [vc.AudioMode.NONE])

    def test_options_respect_rotated_anamorphic_frame_odd_dimensions_and_fractional_fps(self):
        sizes = vc.resolutions(self.source)
        self.assertEqual(sizes[0], vc.Resolution(None, 576, 768))
        self.assertEqual(sizes[1], vc.Resolution(480, 480, 640))
        self.assertEqual(vc.frame_rates(self.source), [None, 25, 24, 15])
        self.assertEqual(vc.frame_rates(replace(self.source, fps=None)), [None])

        # Dimensoes codificadas impares sem resize explicito recebem filtro de paridade
        odd_meta = replace(self.hd60, width=1281, height=721)
        caps = _caps("libx264")
        cfg = vc.ConversionConfig(codec=vc.Codec.H264, fps=30, audio=vc.AudioMode.COPY)
        args = vc.conversion_arguments(odd_meta, caps, cfg, "in.mp4", "out.mp4")
        self.assertTrue(_has_pair(args, "-vf", "scale=max(2\\,trunc(iw/2)*2):max(2\\,trunc(ih/2)*2),fps=30"))

    def test_balanced_preset_on_720p30_keeps_resolution_and_fps_while_reducing_bitrate(self):
        caps = _caps("h264_nvenc", "libx264")
        v720 = vc.VideoMeta(
            1280, 720, 0, "h264", 1, "aac", 10_000, 3_308_007, 2_507_000, 128_000, 30.0,
        )
        balanced = vc.build_preset(v720, caps, vc.Preset.BALANCED)
        self.assertIsNone(balanced.short_edge)
        self.assertIsNone(balanced.fps)
        self.assertEqual(balanced.auto_profile, vc.AutoProfile.BALANCED)
        self.assertFalse(vc.copies_video(v720, balanced))
        self.assertLess(vc.effective_video_bps(v720, balanced), v720.video_bps)

    def test_plan_commands_single_source_of_truth_between_preview_and_execution(self):
        caps = _caps("h264_nvenc", "hevc_nvenc", "libx264", "libx265")
        balanced = vc.build_preset(self.hd60, caps, vc.Preset.BALANCED)
        planned = vc.plan_commands(
            self.hd60, caps, balanced,
            input_path=r"C:\meus videos\clip teste.mp4",
            output_path=r"C:\saida\clip teste_convertido.mp4",
            parallel=vc.ParallelConfig(enabled=False),
            cpu_count=8,
        )
        direct = vc.conversion_arguments(
            self.hd60, caps, balanced,
            r"C:\meus videos\clip teste.mp4",
            r"C:\saida\clip teste_convertido.mp4",
        )
        self.assertEqual(len(planned), 1)
        self.assertEqual(planned[0].arguments, direct)

        # Mudar qualquer opcao altera o comando planejado
        share = vc.plan_commands(
            self.hd60, caps, vc.build_preset(self.hd60, caps, vc.Preset.SHARE),
            input_path="in.mp4", output_path="out.mp4", parallel=vc.ParallelConfig(), cpu_count=8,
        )
        hevc = vc.plan_commands(
            self.hd60, caps, replace(balanced, codec=vc.Codec.HEVC),
            input_path="in.mp4", output_path="out.mp4", parallel=vc.ParallelConfig(), cpu_count=8,
        )
        cpu_caps = caps.with_cpu_fallback(vc.Codec.H264)
        cpu_slow = vc.plan_commands(
            self.hd60, cpu_caps, replace(balanced, speed=vc.Speed.SLOW),
            input_path="in.mp4", output_path="out.mp4", parallel=vc.ParallelConfig(), cpu_count=8,
        )
        self.assertNotEqual(planned[0].arguments, share[0].arguments)
        self.assertNotEqual(planned[0].arguments, hevc[0].arguments)
        self.assertTrue(_has_pair(cpu_slow[0].arguments, "-preset", "slow"))

    def test_segment_plan_uses_actual_worker_count_with_logical_cpu_budget(self):
        caps = _caps("libx264")
        config = vc.build_preset(self.hd60, caps, vc.Preset.BALANCED)
        shared = dict(
            input_path="in.mp4", output_path="out.mp4", parallel=vc.ParallelConfig(True, 6),
            cpu_count=18, keyframes_ms=[0, 20_000, 40_000], keyframes_scanned=True,
        )
        planned = vc.plan_commands(self.hd60, caps, config, logical_cpu_count=36, **shared)
        self.assertEqual(planned[1].repetitions, 3)
        self.assertEqual(planned[1].arguments, vc.parallel_segment_arguments(
            self.hd60, caps, config, "part_00000.mkv", "chunk_00000.mp4",
            threads=vc.ThreadSettings(12, 12, 1),
        ))
        fallback = vc.plan_commands(self.hd60, caps, config, **shared)
        self.assertTrue(_has_pair(fallback[1].arguments, "-threads:v", "6"))

    def test_segment_plan_uses_encoder_aware_defaults_with_overrides(self):
        caps = _caps("h264_qsv")
        config = vc.build_preset(self.hd60, caps, vc.Preset.BALANCED)
        parallel = vc.ParallelConfig(True, threads=vc.ThreadOverrides(0, 9, 3))
        planned = vc.plan_commands(
            self.hd60, caps, config, input_path="in.mp4", output_path="out.mp4",
            parallel=parallel, cpu_count=18,
        )
        self.assertEqual(planned[1].repetitions, 2)
        self.assertNotIn("-threads", planned[1].arguments)
        self.assertNotIn("-threads:v", planned[1].arguments)
        self.assertTrue(_has_pair(planned[1].arguments, "-filter_threads", "3"))

    def test_segment_plan_without_internal_keyframes_keeps_manual_threads_in_direct_fallback(self):
        caps = _caps("libx264")
        config = vc.build_preset(self.hd60, caps, vc.Preset.BALANCED)
        parallel = vc.ParallelConfig(True, 6, threads=vc.ThreadOverrides(0, 9, None))
        planned = vc.plan_commands(
            self.hd60, caps, config, input_path="in.mp4", output_path="out.mp4",
            parallel=parallel, cpu_count=18, keyframes_ms=[0], keyframes_scanned=True,
        )
        self.assertEqual(len(planned), 1)
        self.assertEqual(planned[0].arguments, vc.conversion_arguments(
            self.hd60, caps, config, "in.mp4", "out.mp4", threads=vc.ThreadSettings(None, 9, None),
        ))

    def test_command_builders_scope_effective_threads_to_decode_video_encode_and_filters(self):
        config = vc.ConversionConfig(vc.Codec.H264, short_edge=720, video_bps=1_000_000)
        thread_settings = vc.ThreadSettings(decoder=4, encoder=11, filters=2)
        for build in (vc.conversion_arguments, vc.parallel_segment_arguments):
            for enc in ("libx264", "h264_nvenc"):
                with self.subTest(build=build.__name__, enc=enc):
                    args = build(
                        self.hd60, _caps(enc), config, "in.mkv", "out.mp4",
                        worker_threads=7, filter_threads=9, threads=thread_settings,
                    )
                    i = args.index("-i")
                    self.assertTrue(_has_pair(args[:i], "-threads", "4"))
                    self.assertTrue(_has_pair(args[:i], "-filter_threads", "2"))
                    self.assertNotIn("-threads:v", args[:i])
                    self.assertNotIn("-filter_threads", args[i:])
                    self.assertNotIn("-threads", args[i:])
                    if vc.is_hardware_encoder(enc):
                        self.assertNotIn("-threads:v", args)
                    else:
                        self.assertTrue(_has_pair(args[i:], "-threads:v", "11"))

    def test_omitted_effective_threads_override_all_legacy_flags(self):
        caps = _caps("libx264")
        config = vc.build_preset(self.hd60, caps, vc.Preset.BALANCED)
        for build in (vc.conversion_arguments, vc.parallel_segment_arguments):
            with self.subTest(build=build.__name__):
                args = build(
                    self.hd60, caps, config, "in.mkv", "out.mp4",
                    worker_threads=9, filter_threads=9, threads=vc.ThreadSettings(),
                )
                self.assertFalse({"-threads", "-threads:v", "-filter_threads"}.intersection(args))

    def test_copy_video_omits_thread_flags_even_with_audio_recode(self):
        caps = _caps("libx264")
        config = vc.ConversionConfig(vc.Codec.H264, audio=vc.AudioMode.AAC128)
        for threads in (None, vc.ThreadSettings(6, 7, 8)):
            with self.subTest(threads=threads):
                args = vc.conversion_arguments(
                    self.hd60, caps, config, "in.mkv", "out.mp4",
                    worker_threads=9, filter_threads=9, threads=threads,
                )
                self.assertTrue(_has_pair(args, "-c:v", "copy"))
                self.assertTrue(_has_pair(args, "-c:a", "aac"))
                self.assertFalse({"-threads", "-threads:v", "-filter_threads"}.intersection(args))

    def test_x265_builders_cap_out_threads_without_limiting_decode_to_fifteen(self):
        caps = _caps("libx265", path=ENCODER_PATH_CPU)
        config = vc.ConversionConfig(vc.Codec.HEVC, short_edge=720, video_bps=1_000_000)
        for build in (vc.conversion_arguments, vc.parallel_segment_arguments):
            for threads, output_flag in ((None, "-threads"), (vc.ThreadSettings(36, 36, 3), "-threads:v")):
                with self.subTest(build=build.__name__, threads=threads):
                    args = build(
                        self.hd60, caps, config, "in.mkv", "out.mp4",
                        worker_threads=36, filter_threads=3, threads=threads,
                    )
                    i = args.index("-i")
                    self.assertTrue(_has_pair(args[:i], "-threads", "36"))
                    self.assertTrue(_has_pair(args[i:], output_flag, "15"))

    def test_recommends_segments_only_when_default_count_leaves_thirty_seconds_per_part(self):
        cpu_caps = _caps("libx264", path=ENCODER_PATH_CPU)
        cases = [
            (_caps("h264_nvenc"), 120_000), (cpu_caps, 180_000), (_caps("h264_amf"), 60_000),
        ]
        for caps, threshold_ms in cases:
            with self.subTest(caps=caps, threshold_ms=threshold_ms):
                config = vc.build_preset(self.hd60, caps, vc.Preset.BALANCED)
                below = replace(self.hd60, duration_ms=threshold_ms - 1)
                threshold = replace(self.hd60, duration_ms=threshold_ms)
                self.assertFalse(vc.recommended_single_parallel(below, caps, config, 18))
                self.assertTrue(vc.recommended_single_parallel(threshold, caps, config, 18))
        config = vc.build_preset(self.hd60, cpu_caps, vc.Preset.BALANCED)
        self.assertFalse(vc.recommended_single_parallel(replace(self.hd60, duration_ms=400_000), cpu_caps, config, 1))

    def test_automatic_recommendation_excludes_video_copy_and_missing_encoder(self):
        meta = replace(self.hd60, duration_ms=400_000)
        caps = _caps("h264_nvenc")
        copy = vc.build_preset(meta, caps, vc.Preset.CURRENT)
        recode = vc.build_preset(meta, caps, vc.Preset.BALANCED)
        self.assertFalse(vc.recommended_single_parallel(meta, caps, copy, 18))
        self.assertFalse(vc.recommended_single_parallel(meta, _caps(), recode, 18))
        self.assertFalse(vc.recommended_single_parallel(replace(meta, duration_ms=None), caps, recode, 18))

    def test_duration_for_automatic_recommendation_does_not_change_manual_eligibility(self):
        caps = _caps("h264_nvenc")
        meta = replace(self.hd60, duration_ms=1_000)
        config = vc.build_preset(meta, caps, vc.Preset.BALANCED)
        self.assertFalse(vc.recommended_single_parallel(meta, caps, config, 18))
        self.assertTrue(vc.can_use_parallel(meta, caps, config, vc.ParallelConfig(True, 2), 18))

    def test_parse_ffprobe_metadata_ignores_attached_pic_and_handles_rotations(self):
        payload = {
            "format": {
                "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
                "duration": "12.500",
                "size": "3500000",
                "bit_rate": "2240000",
            },
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "mjpeg", "width": 600, "height": 600, "disposition": {"attached_pic": 1}},
                {
                    "index": 1, "codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080,
                    "bit_rate": "2000000", "avg_frame_rate": "30000/1001", "sample_aspect_ratio": "1:1",
                    "disposition": {"attached_pic": 0},
                    "side_data_list": [{"rotation": -90}],
                },
                {"index": 2, "codec_type": "audio", "codec_name": "aac", "bit_rate": "128000", "sample_rate": "48000", "channels": 2},
            ],
        }
        meta = vc.parse_ffprobe_metadata(payload)
        self.assertEqual(meta.video_index, 1)
        self.assertEqual(meta.audio_index, 2)
        self.assertEqual(meta.rotation, 270)
        self.assertAlmostEqual(meta.fps, 29.97, places=2)
        self.assertEqual(meta.duration_ms, 12_500)

        # Tag legado rotate=90 (horario) -> anti-horario -90 -> normalizado 270
        legacy = json.loads(json.dumps(payload))
        del legacy["streams"][1]["side_data_list"]
        legacy["streams"][1]["tags"] = {"rotate": "90"}
        self.assertEqual(vc.parse_ffprobe_metadata(legacy).rotation, 270)

        # Rotacao nao ortogonal e rejeitada
        bad_rot = json.loads(json.dumps(payload))
        bad_rot["streams"][1]["side_data_list"] = [{"rotation": 45}]
        with self.assertRaises(ValueError):
            vc.parse_ffprobe_metadata(bad_rot)

    def test_parse_custom_inputs_and_custom_arguments(self):
        valid = vc.parse_custom_inputs("1600", "900", "45", "3500")
        self.assertTrue(valid.is_valid)
        self.assertEqual((valid.custom_width, valid.custom_height, valid.fps, valid.video_bps), (1600, 900, 45, 3_500_000))

        blank = vc.parse_custom_inputs("", "", "", "")
        self.assertTrue(blank.is_valid)
        self.assertEqual((blank.custom_width, blank.custom_height, blank.fps, blank.video_bps), (None, None, None, None))

        odd = vc.parse_custom_inputs("1281", "720", "30", "1500")
        self.assertFalse(odd.is_valid)
        self.assertIsNotNone(odd.width_error)
        self.assertIsNone(odd.height_error)

        half = vc.parse_custom_inputs("1280", "", "", "")
        self.assertFalse(half.is_valid)
        self.assertIsNotNone(half.height_error)

        bad = vc.parse_custom_inputs("1280", "720", "0", "999999")
        self.assertFalse(bad.is_valid)
        self.assertIsNotNone(bad.fps_error)
        self.assertIsNotNone(bad.bitrate_error)

        caps = _caps("h264_nvenc", "libx264")
        custom_cfg = vc.ConversionConfig(
            codec=vc.Codec.H264, custom_width=2560, custom_height=1440,
            fps=90, video_bps=20_000_000, audio=vc.AudioMode.COPY, custom_values=True,
        )
        self.assertFalse(vc.copies_video(self.hd60, custom_cfg))
        args = vc.conversion_arguments(self.hd60, caps, custom_cfg, "in.mp4", "out.mp4")
        self.assertTrue(_has_pair(args, "-b:v", "20000000"))
        self.assertTrue(_has_pair(args, "-vf", "scale=2560:1440,setsar=1,fps=90"))

    def test_parallel_eligibility_defaults_keyframes_and_3_stage_arguments(self):
        caps_hw = _caps("h264_nvenc", "hevc_nvenc", "libx264", "libx265")
        caps_cpu = _caps("libx264", "libx265", path=ENCODER_PATH_CPU)
        copy_cfg = vc.build_preset(self.hd60, caps_hw, vc.Preset.CURRENT)
        recode_cfg = vc.build_preset(self.hd60, caps_hw, vc.Preset.BALANCED)
        enabled = vc.ParallelConfig(enabled=True)

        self.assertFalse(vc.is_parallel_eligible(self.hd60, caps_hw, copy_cfg))
        self.assertTrue(vc.is_parallel_eligible(self.hd60, caps_hw, recode_cfg))
        self.assertTrue(vc.can_use_parallel(self.hd60, caps_hw, recode_cfg, enabled, cpu_count=8))
        self.assertFalse(vc.can_use_parallel(self.hd60, caps_hw, recode_cfg, vc.ParallelConfig(True, 1), cpu_count=8))

        # Benchmark final.mp4 (18 nucleos/3060 Ti): GPU trechos default 4
        # (n=4->1.14x, n=10->1.15x); CPU trechos com teto 6 (n=10->0.75x).
        self.assertEqual(vc.resolve_target_segments(enabled, 18, hardware_encoder=True), 4)
        self.assertEqual(vc.resolve_target_segments(enabled, 8, hardware_encoder=False), 6)
        self.assertEqual(vc.resolve_target_segments(vc.ParallelConfig(True, 6), 8, hardware_encoder=True), 6)
        # Benchmark: GPU arquivos n=10 threads_in 12->1.83x (piso 4, teto 12);
        # CPU 1 arquivo threads 36->1.12x (teto 18).
        self.assertEqual(vc.parallel_worker_threads("h264_nvenc", 12, 3), 4)
        self.assertEqual(vc.parallel_worker_threads("h264_nvenc", 18, 2), 9)
        self.assertEqual(vc.parallel_worker_threads("h264_nvenc", 8, 6), 4)
        self.assertEqual(vc.parallel_worker_threads("h264_nvenc", 1, 2), 1)
        self.assertEqual(vc.parallel_worker_threads("libx264", 8, 2), 4)
        self.assertEqual(vc.parallel_worker_threads("libx264", 18, 2), 9)
        self.assertEqual(vc.parallel_worker_threads("libx264", 8, 10), 1)
        self.assertEqual(vc.parallel_filter_threads("h264_nvenc", 12, 3), 4)
        self.assertEqual(vc.parallel_filter_threads("libx264", 8, 2), 2)
        self.assertEqual(vc.parallel_filter_threads("libx264", 8, 8), 1)

        # Paralelismo por arquivos no lote respeita numero pedido ou padrao GPU/CPU
        self.assertEqual(vc.resolve_parallel_file_workers(vc.ParallelConfig(True, None, False), 12, 5, hardware_encoder=True), 1)
        self.assertEqual(vc.resolve_parallel_file_workers(vc.ParallelConfig(True, None, True), 12, 5, hardware_encoder=True), 4)
        self.assertEqual(vc.resolve_parallel_file_workers(vc.ParallelConfig(True, None, True), 12, 5, hardware_encoder=False), 2)
        self.assertEqual(vc.resolve_parallel_file_workers(vc.ParallelConfig(True, 1, True), 12, 5, hardware_encoder=False), 1)
        self.assertEqual(vc.resolve_parallel_file_workers(vc.ParallelConfig(True, 3, True), 12, 5, hardware_encoder=True), 3)
        self.assertEqual(vc.resolve_parallel_file_workers(vc.ParallelConfig(True, 10, True), 12, 4, hardware_encoder=False), 4)

        # Selecao de keyframes
        keyframes = list(range(0, 60_000, 2_000))
        self.assertEqual(vc.select_keyframe_split_points(keyframes, 60_000, 4), [14.0, 30.0, 44.0])
        self.assertEqual(vc.select_keyframe_split_points([0, 50, 25_000, 10_000, 10_000, 59_950], 60_000, 12), [10.0, 25.0])
        self.assertEqual(vc.select_keyframe_split_points([0], 60_000, 4), [])

        # Pipeline de 3 etapas com rotacao 270 -> transpose=1
        rotated = replace(self.source, rotation=270)
        cfg = vc.ConversionConfig(codec=vc.Codec.HEVC, short_edge=480, video_bps=1_200_000, audio=vc.AudioMode.AAC128)
        planned = vc.plan_commands(
            rotated, caps_hw, cfg,
            input_path="clip.mkv", output_path="clip_convertido.mp4",
            parallel=vc.ParallelConfig(enabled=True, requested_segments=3),
            cpu_count=8, keyframes_ms=[0, 3_000, 6_500], keyframes_scanned=True,
        )
        self.assertEqual(len(planned), 3)
        self.assertEqual(planned[1].repetitions, 3)
        self.assertTrue(_has_pair(planned[0].arguments, "-display_rotation:2", "0"))
        self.assertTrue(_has_pair(planned[0].arguments, "-segment_times", "3.000,6.500"))
        self.assertTrue(_has_pair(planned[1].arguments, "-c:v", "hevc_nvenc"))
        self.assertTrue(_has_pair(planned[1].arguments, "-vf", "transpose=1,scale=480:640,setsar=1"))
        self.assertTrue(_has_pair(planned[1].arguments, "-video_track_timescale", "90000"))
        # GPU: -threads e -filter_threads antes de -i (sem -threads redundante depois de -i)
        # Orcamento ativo: 8 nucleos / 3 workers -> 2, sem piso 4 da API legada.
        idx_i_hw = planned[1].arguments.index("-i")
        self.assertTrue(_has_pair(planned[1].arguments[:idx_i_hw], "-threads", "2"))
        self.assertTrue(_has_pair(planned[1].arguments[:idx_i_hw], "-filter_threads", "2"))
        self.assertNotIn("-threads", planned[1].arguments[idx_i_hw:])

        # CPU: -threads antes de -i (decoder) E depois de -i (encoder)
        seg_cpu = vc.parallel_segment_arguments(
            rotated, caps_cpu, cfg, "part.mkv", "chunk.mp4", worker_threads=4, filter_threads=2,
        )
        idx_i_cpu = seg_cpu.index("-i")
        self.assertTrue(_has_pair(seg_cpu[:idx_i_cpu], "-threads", "4"))
        self.assertTrue(_has_pair(seg_cpu[:idx_i_cpu], "-filter_threads", "2"))
        self.assertTrue(_has_pair(seg_cpu[idx_i_cpu:], "-threads", "4"))

        # conversion_arguments: sem worker_threads nao passa -threads; com worker_threads passa conforme CPU/GPU
        direct_default = vc.conversion_arguments(self.hd60, caps_cpu, recode_cfg, "in.mp4", "out.mp4")
        self.assertNotIn("-threads", direct_default)
        self.assertNotIn("-filter_threads", direct_default)
        direct_cpu = vc.conversion_arguments(
            self.hd60, caps_cpu, recode_cfg, "in.mp4", "out.mp4", worker_threads=3, filter_threads=2,
        )
        idx_direct_cpu = direct_cpu.index("-i")
        self.assertTrue(_has_pair(direct_cpu[:idx_direct_cpu], "-threads", "3"))
        self.assertTrue(_has_pair(direct_cpu[:idx_direct_cpu], "-filter_threads", "2"))
        self.assertTrue(_has_pair(direct_cpu[idx_direct_cpu:], "-threads", "3"))
        direct_hw = vc.conversion_arguments(
            self.hd60, caps_hw, recode_cfg, "in.mp4", "out.mp4", worker_threads=4, filter_threads=4,
        )
        idx_direct_hw = direct_hw.index("-i")
        self.assertTrue(_has_pair(direct_hw[:idx_direct_hw], "-threads", "4"))
        self.assertTrue(_has_pair(direct_hw[:idx_direct_hw], "-filter_threads", "4"))
        self.assertNotIn("-threads", direct_hw[idx_direct_hw:])
        self.assertTrue(_has_pair(planned[2].arguments, "-map", "0:v:0"))
        self.assertTrue(_has_pair(planned[2].arguments, "-map", "1:3"))
        self.assertTrue(_has_pair(planned[2].arguments, "-c:a", "aac"))
        self.assertTrue(_has_pair(planned[2].arguments, "-b:a", "128000"))
        self.assertTrue(_has_pair(planned[2].arguments, "-movflags", "+faststart"))

        # Mesmo sem áudio, a segunda entrada é a fonte de tags e capítulos.
        concat_no_audio = vc.parallel_concat_arguments(
            rotated, caps_cpu, replace(cfg, audio=vc.AudioMode.NONE), "list.txt", "in.mp4", "out.mp4",
        )
        self.assertEqual(concat_no_audio.count("-i"), 2)
        self.assertTrue(_has_pair(concat_no_audio, "-map_metadata", "1"))
        self.assertTrue(_has_pair(concat_no_audio, "-map_chapters", "1"))
        self.assertIn("-an", concat_no_audio)

    def test_formatters_statistics_and_json_roundtrip(self):
        self.assertEqual(vc.format_container_name("mov,mp4,3gp,3g2,mj2", "video.mp4"), "MP4")
        self.assertEqual(vc.format_container_name("mov,mp4,3gp,3g2,mj2", "clip.mov"), "MOV")
        self.assertEqual(vc.format_container_name("matroska,webm", "video.webm"), "WebM")
        self.assertEqual(vc.format_container_name("matroska,webm", "video.mkv"), "MKV")
        self.assertEqual(vc.format_container_name("avi", "clip.avi"), "AVI")
        self.assertEqual(vc.format_container_name("", ""), "desconhecido")

        self.assertEqual(vc.parse_ffmpeg_progress_time_ms("out_time=00:01:23.456789\nprogress=continue"), 83_456)
        self.assertIsNone(vc.parse_ffmpeg_progress_time_ms("out_time=N/A"))

        stats = vc.format_statistics(
            elapsed_ms=8_000,
            media_duration_ms=12_000,
            original_size_bytes=12_000_000,
            output_size_bytes=3_000_000,
            ffmpeg_speed=2.5,
            encoder_used="h264_nvenc",
            output_meta=self.hd60,
        )
        self.assertIn("Tempo de processamento: 00:00:08.000", stats)
        self.assertIn("Mídia processada: 00:00:12.000", stats)
        self.assertIn("Eficiência: 1.50x", stats)
        self.assertIn("Velocidade de processamento: 2.50x", stats)
        self.assertIn("Redução absoluta: 9 MB", stats)
        self.assertIn("Redução percentual: 75%", stats)
        self.assertIn("1920 × 1080", stats)
        self.assertIn("Encoder: h264_nvenc", stats)

        # Roundtrip JSON para RecoveryJob
        cfg = vc.ConversionConfig(
            codec=vc.Codec.HEVC, short_edge=720, fps=30, video_bps=1_500_000,
            audio=vc.AudioMode.AAC128, speed=vc.Speed.SLOW, auto_profile=vc.AutoProfile.BALANCED,
        )
        self.assertEqual(vc.meta_from_dict(json.loads(json.dumps(vc.meta_to_dict(self.source)))), self.source)
        self.assertEqual(vc.config_from_dict(json.loads(json.dumps(vc.config_to_dict(cfg)))), cfg)

    def test_compact_video_info_and_simplified_estimate_labels(self):
        caps = _caps("h264_nvenc", "libx264")
        v43 = vc.VideoMeta(
            width=1024, height=768, video_index=0, video_codec="h264",
            audio_index=1, audio_codec="aac", duration_ms=332_000,
            size_bytes=128_000_000, video_bps=3_200_000, audio_bps=128_000,
            fps=30.0, format_name="mov,mp4,m4a",
        )
        details = vc.format_original_details(v43, "video_original.mp4")
        self.assertIn("Tamanho: 128 MB", details)
        self.assertIn("Duração: 00:05:32", details)
        self.assertIn("Resolução: 1024 × 768 (1,33:1)", details)
        self.assertIn("FPS: 30", details)
        self.assertIn("Bitrate: 3,2 Mbps", details)
        self.assertIn("Codec: H.264", details)
        self.assertIn("Áudio: AAC, 128 kbps", details)
        self.assertIn("Formato: MP4", details)
        self.assertLess(details.index("Formato:"), details.index("Áudio:"))

        portrait = vc.VideoMeta(1920, 1080, 0, "h264", 1, "aac", 10_000, 5_000_000, 3_000_000, 128_000, 30.0, rotation=90)
        p_details = vc.format_original_details(portrait, "retrato.mp4")
        self.assertIn("1080 × 1920 (0,56:1)", p_details)

        share_cfg = vc.build_preset(self.hd60, caps, vc.Preset.SHARE)
        share_est = vc.estimate(self.hd60, share_cfg, caps)
        summary = vc.format_estimate_summary(self.hd60, share_cfg, caps, share_est)
        self.assertIn("Economia:", summary)
        self.assertNotIn("Economia estimada:", summary)
        self.assertNotIn("Bitrate:", summary)
        self.assertNotIn("Bitrate de vídeo estimado:", summary)
        self.assertNotIn("Modo:", summary)
        self.assertEqual(len([ln for ln in summary.splitlines() if ln.strip()]), 2)

        curr_cfg = vc.build_preset(self.hd60, caps, vc.Preset.CURRENT)
        curr_summary = vc.format_estimate_summary(self.hd60, curr_cfg, caps, vc.estimate(self.hd60, curr_cfg, caps))
        self.assertIn("Tamanho:", curr_summary)
        self.assertEqual(len([ln for ln in curr_summary.splitlines() if ln.strip()]), 2)

    def test_batch_options_adaptation_and_consolidated_estimates(self):
        caps = _caps("h264_nvenc", "hevc_nvenc", "libx264", "libx265")
        land_1080 = vc.VideoMeta(1920, 1080, 0, "h264", 1, "aac", 60_000, 60_000_000, 8_000_000, 128_000, 60.0)
        port_1080 = vc.VideoMeta(1920, 1080, 0, "h264", 1, "aac", 30_000, 30_000_000, 8_000_000, 128_000, 30.0, rotation=90)
        small_480_opus = vc.VideoMeta(854, 480, 0, "vp9", 1, "opus", 20_000, 8_000_000, 2_500_000, 96_000, 24.0)
        silent_360 = vc.VideoMeta(640, 360, 0, "h264", None, None, 10_000, 2_000_000, 1_200_000, None, 24.0)
        metas = [land_1080, port_1080, small_480_opus, silent_360]

        self.assertEqual(vc.batch_resolutions(metas), [None, 720, 480, 360, 240])
        self.assertEqual(vc.batch_frame_rates(metas), [None, 50, 30, 25, 24, 15])

        info = vc.format_batch_info(metas)
        self.assertIn("Vídeos selecionados: 4", info)
        self.assertIn("Duração total: 00:02:00", info)
        self.assertIn("Tamanho total: 100 MB", info)

        shared = vc.ConversionConfig(
            codec=vc.Codec.H264, short_edge=720, fps=30, audio=vc.AudioMode.COPY, auto_profile=vc.AutoProfile.BALANCED,
        )
        batch_plan = vc.plan_batch(metas, caps, shared, preset=None)
        self.assertEqual(batch_plan.count, 4)
        self.assertEqual(batch_plan.total_original_bytes, 100_000_000)
        self.assertIsNotNone(batch_plan.total_estimated_bytes)
        self.assertLess(batch_plan.total_estimated_bytes, batch_plan.total_original_bytes)

        p0 = batch_plan.items[0]
        self.assertEqual((p0.target_resolution.width, p0.target_resolution.height), (1280, 720))
        self.assertEqual(p0.config.fps, 30)
        self.assertEqual(p0.config.audio, vc.AudioMode.COPY)

        p1 = batch_plan.items[1]
        self.assertEqual((p1.target_resolution.width, p1.target_resolution.height), (720, 1280))
        self.assertIsNone(p1.config.fps)

        p2 = batch_plan.items[2]
        self.assertEqual((p2.target_resolution.width, p2.target_resolution.height), (854, 480))
        self.assertIsNone(p2.config.short_edge)
        self.assertIsNone(p2.config.fps)
        self.assertEqual(p2.config.audio, vc.AudioMode.AAC128)
        self.assertGreaterEqual(len(p2.adaptations), 2)

        p3 = batch_plan.items[3]
        self.assertEqual((p3.target_resolution.width, p3.target_resolution.height), (640, 360))
        self.assertIsNone(p3.config.fps)
        self.assertEqual(p3.config.audio, vc.AudioMode.NONE)

        for idx, item in enumerate(batch_plan.items):
            args = vc.conversion_arguments(item.meta, caps, item.config, f"in_{idx}.mp4", f"out_{idx}.mp4")
            self.assertIn("-i", args)

        custom_shared = vc.ConversionConfig(
            codec=vc.Codec.H264, custom_width=900, custom_height=500, fps=25, audio=vc.AudioMode.COPY, custom_values=True,
        )
        c_plan = vc.plan_batch(metas, caps, custom_shared, preset=None)
        self.assertGreater(c_plan.items[0].target_resolution.width, c_plan.items[0].target_resolution.height)
        self.assertLessEqual(c_plan.items[0].target_resolution.width, 900)
        self.assertLessEqual(c_plan.items[0].target_resolution.height, 500)
        self.assertLess(c_plan.items[1].target_resolution.width, c_plan.items[1].target_resolution.height)
        self.assertLessEqual(c_plan.items[1].target_resolution.width, 500)
        self.assertLessEqual(c_plan.items[1].target_resolution.height, 900)
        self.assertEqual((c_plan.items[3].target_resolution.width, c_plan.items[3].target_resolution.height), (640, 360))

        est_summary = vc.format_batch_estimate_summary(batch_plan, shared_config=shared)
        self.assertIn("Economia:", est_summary)
        self.assertNotIn("Modo:", est_summary)
        self.assertNotIn("Bitrate:", est_summary)
        self.assertEqual(len([ln for ln in est_summary.splitlines() if ln.strip()]), 2)
        stats_summary = vc.format_batch_statistics(
            elapsed_ms=10_000, total_count=4, succeeded_count=3, failed_count=1,
            media_duration_ms=110_000, original_size_bytes=98_000_000, output_size_bytes=25_000_000,
            encoders_used=["h264_nvenc"],
        )
        self.assertIn("3 de 4 convertido(s)", stats_summary)
        self.assertIn("1 falha(s)", stats_summary)
        self.assertIn("Economia:", stats_summary)


class ConversionThreadProfilesTests(unittest.TestCase):
    def test_direct_profile_omits_all_thread_flags_by_default(self):
        for encoder in ("libx264", "libx265", "h264_nvenc", "hevc_qsv", "h264_amf"):
            with self.subTest(encoder=encoder):
                self.assertEqual(
                    vc.conversion_thread_settings(encoder, vc.ConversionMode.SINGLE, 18, 36, 1),
                    vc.ThreadSettings(),
                )

    def test_nvenc_profiles_match_calibrated_concurrency(self):
        files = vc.ConversionMode.FILES
        segments = vc.ConversionMode.SEGMENTS
        cases = [
            (segments, 18, 4, vc.ThreadSettings(4, None, 4)),
            (segments, 18, 10, vc.ThreadSettings(8, None, 1)),
            (segments, 24, 12, vc.ThreadSettings(8, None, 1)),
            (files, 18, 2, vc.ThreadSettings(8, None, 4)),
            (files, 18, 3, vc.ThreadSettings(6, None, 4)),
            (files, 18, 5, vc.ThreadSettings()),
            (files, 18, 8, vc.ThreadSettings(2, None, 2)),
            (files, 18, 10, vc.ThreadSettings(12, None, 1)),
            (files, 8, 5, vc.ThreadSettings(1, None, 1)),
            (files, 8, 10, vc.ThreadSettings(5, None, 1)),
        ]
        for mode, cores, workers, expected in cases:
            with self.subTest(mode=mode, cores=cores, workers=workers):
                self.assertEqual(
                    vc.conversion_thread_settings("hevc_nvenc", mode, cores, cores * 2, workers), expected,
                )

    def test_cpu_parallel_profiles_use_separate_physical_and_logical_budgets(self):
        files = vc.ConversionMode.FILES
        segments = vc.ConversionMode.SEGMENTS
        cases = [
            ("libx264", files, 18, 36, 2, vc.ThreadSettings(18, 18)),
            ("libx264", files, 18, 36, 3, vc.ThreadSettings(6, 6, 2)),
            ("libx264", files, 8, 8, 10, vc.ThreadSettings(1, 1, 1)),
            ("libx264", segments, 18, 36, 6, vc.ThreadSettings(6, 6, 1)),
            ("libx264", segments, 32, 64, 2, vc.ThreadSettings(16, 16, 1)),
            ("libx265", files, 18, 36, 2, vc.ThreadSettings(8, 8, 2)),
            ("libx265", segments, 64, 128, 2, vc.ThreadSettings(8, 8, 2)),
        ]
        for encoder, mode, cores, logical, workers, expected in cases:
            with self.subTest(encoder=encoder, mode=mode, cores=cores, workers=workers):
                self.assertEqual(vc.conversion_thread_settings(encoder, mode, cores, logical, workers), expected)

    def test_other_hardware_encoders_do_not_use_nvenc_calibration(self):
        for encoder in ("h264_amf", "hevc_qsv", "hevc_vaapi"):
            with self.subTest(encoder=encoder):
                settings = vc.conversion_thread_settings(encoder, vc.ConversionMode.FILES, 18, 36, 10)
                self.assertEqual(settings, vc.ThreadSettings(1, None, 1))

    def test_thread_overrides_replace_each_field_independently(self):
        settings = vc.conversion_thread_settings(
            "libx264", vc.ConversionMode.FILES, 18, 36, 3,
            overrides=vc.ThreadOverrides(decoder=0, filters=13),
        )
        self.assertEqual(settings, vc.ThreadSettings(None, 6, 13))

    def test_manual_x265_encoder_threads_are_capped_to_valid_frame_count(self):
        overrides = vc.ThreadOverrides(decoder=1000, encoder=36, filters=0)
        self.assertEqual(
            vc.conversion_thread_settings("libx265", vc.ConversionMode.SINGLE, 18, 36, 1, overrides=overrides),
            vc.ThreadSettings(256, 15, None),
        )

    def test_hardware_encoder_ignores_manual_output_threads(self):
        overrides = vc.ThreadOverrides(decoder=10, encoder=20, filters=30)
        self.assertEqual(
            vc.conversion_thread_settings("h264_nvenc", vc.ConversionMode.SINGLE, 18, 36, 1, overrides=overrides),
            vc.ThreadSettings(10, None, 30),
        )

    def test_copy_or_missing_encoder_ignores_all_thread_overrides(self):
        overrides = vc.ThreadOverrides(decoder=5, encoder=6, filters=7)
        for encoder in (None, "copy"):
            with self.subTest(encoder=encoder):
                self.assertEqual(
                    vc.conversion_thread_settings(encoder, vc.ConversionMode.FILES, 18, 36, 2, overrides=overrides),
                    vc.ThreadSettings(),
                )

    def test_thread_overrides_roundtrip_keeps_default_ffmpeg_auto_and_manual_distinct(self):
        overrides = vc.ThreadOverrides(None, 0, 17)
        parallel = vc.ParallelConfig(True, 2, True, overrides)
        self.assertEqual(vc.ParallelConfig().threads, vc.ThreadOverrides())
        self.assertEqual(parallel.threads, overrides)
        data = vc.thread_overrides_to_dict(parallel.threads)
        self.assertEqual(data, {"decoder": None, "encoder": 0, "filters": 17})
        self.assertEqual(vc.thread_overrides_from_dict(json.loads(json.dumps(data))), overrides)

    def test_saved_invalid_or_out_of_range_overrides_are_safe(self):
        for data in (None, [], "x", {"decoder": True, "encoder": -5, "filters": 2.5}):
            with self.subTest(data=data):
                self.assertEqual(vc.thread_overrides_from_dict(data), vc.ThreadOverrides())
        self.assertEqual(
            vc.thread_overrides_from_dict({"decoder": " 9 ", "encoder": 9000, "unknown": 12}),
            vc.ThreadOverrides(9, vc.MAX_CONVERSION_THREADS, None),
        )


class ParallelWorkerCountTests(unittest.TestCase):
    def test_default_segment_counts_are_bounded_by_encoder_family(self):
        for cpu, encoder, expected in [
            (1, "h264_nvenc", 1), (4, "h264_nvenc", 4), (18, "hevc_nvenc", 4),
            (8, "h264_amf", 2), (18, "hevc_qsv", 2), (1, "hevc_qsv", 1),
            (1, "libx264", 1), (2, "libx264", 1), (4, "libx264", 3), (18, "libx265", 6),
        ]:
            with self.subTest(cpu=cpu, encoder=encoder):
                self.assertEqual(vc.default_parallel_segments(cpu, encoder=encoder), expected)
        self.assertEqual(vc.default_parallel_segments(18, hardware_encoder=True), 4)
        self.assertEqual(vc.default_parallel_segments(18, hardware_encoder=True, encoder="libx264"), 6)

    def test_default_file_counts_are_bounded_by_encoder_family(self):
        for cpu, encoder, expected in [
            (1, "h264_nvenc", 1), (4, "h264_nvenc", 2), (9, "h264_nvenc", 3),
            (12, "hevc_nvenc", 4), (18, "hevc_nvenc", 5), (64, "hevc_nvenc", 5),
            (1, "hevc_qsv", 1), (18, "hevc_qsv", 2), (18, "h264_amf", 2),
            (1, "libx264", 1), (4, "libx264", 2), (18, "libx265", 2),
        ]:
            with self.subTest(cpu=cpu, encoder=encoder):
                self.assertEqual(vc.default_parallel_files(cpu, encoder=encoder), expected)
        self.assertEqual(vc.default_parallel_files(18, hardware_encoder=True), 5)
        self.assertEqual(vc.default_parallel_files(18, hardware_encoder=True, encoder="libx264"), 2)

    def test_worker_resolvers_sanitize_counts_from_historical_snapshots(self):
        cases = [("10", 10), (" 1000 ", 64), (None, None), ("auto", None), (True, None), (2.5, None), ([], None)]
        for requested, expected in cases:
            with self.subTest(requested=requested):
                parallel = vc.ParallelConfig(True, requested, True)
                self.assertEqual(vc.resolve_target_segments(parallel, 18, encoder="h264_nvenc"), expected or 4)
                self.assertEqual(vc.resolve_parallel_file_workers(parallel, 18, 100, encoder="h264_nvenc"), expected or 5)

    def test_resolvers_apply_encoder_aware_defaults_and_bound_only_unsafe_manual_counts(self):
        auto = vc.ParallelConfig(True, 0, True)
        self.assertEqual(vc.resolve_target_segments(auto, 18, encoder="hevc_qsv"), 2)
        self.assertEqual(vc.resolve_parallel_file_workers(auto, 18, 10, encoder="h264_amf"), 2)
        manual = replace(auto, requested_segments=10)
        self.assertEqual(vc.resolve_target_segments(manual, 18, encoder="hevc_qsv"), 10)
        self.assertEqual(vc.resolve_parallel_file_workers(manual, 18, 6, encoder="h264_amf"), 6)
        self.assertEqual(vc.resolve_parallel_file_workers(manual, 18, 1, encoder="h264_amf"), 1)
        self.assertEqual(vc.resolve_parallel_file_workers(replace(manual, enabled=False), 18, 7), 1)
        excessive = replace(auto, requested_segments=1000)
        self.assertEqual(vc.MAX_CONVERSION_PROCESSES, 64)
        self.assertEqual(vc.resolve_target_segments(excessive, 18, encoder="h264_nvenc"), 64)
        self.assertEqual(vc.resolve_parallel_file_workers(excessive, 18, 100), 64)


if __name__ == "__main__":
    unittest.main()
