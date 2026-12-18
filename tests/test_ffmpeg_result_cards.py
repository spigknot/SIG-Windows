"""Testes do quadro verde de estatísticas nas abas de ferramentas FFmpeg."""

from __future__ import annotations

import sys
import tempfile
import threading
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ffmpeg_tools_panel import FfmpegToolsPanel, VideoAcceleration  # noqa: E402
from sig_app import SigApp  # noqa: E402
from video_encoders import catalog_options  # noqa: E402


class FfmpegResultCardsUiTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.geometry("960x800+20+20")
        self.log_box = tk.Text(self.root, height=10, width=80)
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
        self.errors = []
        self.root.report_callback_exception = lambda *err: self.errors.append(err)
        parent = ttk.Frame(self.root, padding=14)
        parent.pack(fill="both", expand=True)
        self.patches = [
            patch.object(FfmpegToolsPanel, "_load_available_accelerations"),
            patch.object(FfmpegToolsPanel, "_offer_ffmpeg_recovery"),
            patch.object(FfmpegToolsPanel, "_show_video_thumbnail"),
            patch.object(FfmpegToolsPanel, "_request_waveform"),
        ]
        for p in self.patches:
            p.start()
        self.panel = FfmpegToolsPanel(parent, self.app)
        self.panel.available_encoder_options = list(catalog_options())
        self.panel.available_accelerations = [
            VideoAcceleration("cpu", "CPU", "libx264"),
        ]
        self.pump()

    def tearDown(self):
        if hasattr(self, "panel"):
            self.panel.shutdown()
        for p in self.patches:
            p.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self.assertEqual(self.errors, [])

    def pump(self):
        self.root.update_idletasks()
        self.root.update()

    def test_all_six_tools_have_bottom_pinned_result_cards(self):
        expected = {
            "cut": "Cortar",
            "extract": "Extrair áudio",
            "rotate": "Girar vídeo",
            "join": "Juntar áudios/vídeos",
            "insert_audio": "Inserir áudio",
            "clean": "Limpar áudio",
        }
        for key, tool_name in expected.items():
            self.assertIn(key, self.panel.tool_result_cards)
            card = self.panel.tool_result_cards[key]
            self.assertEqual(card.result_pin.pack_info().get("side"), "bottom")
            self.assertFalse(card.result_card.winfo_ismapped())
            self.panel._select_ffmpeg_tool(tool_name)
            self.pump()
            out_path = Path(rf"C:\saida\{key}_out.{'wav' if key in ('extract', 'insert_audio', 'clean') else 'mp4'}")
            card.show_single(out_path, "Tempo: 2.0s\nModo: Teste")
            self.pump()
            self.assertTrue(card.result_card.winfo_ismapped())
            self.assertTrue(card.open_output_file_button.winfo_ismapped())
            self.assertTrue(card.open_output_folder_button.winfo_ismapped())
            card.clear()
            self.pump()
            self.assertFalse(card.result_card.winfo_ismapped())

    def test_extract_batch_hides_open_file_button(self):
        self.panel._select_ffmpeg_tool("Extrair áudio")
        self.pump()
        card = self.panel.tool_result_cards["extract"]
        card.show_batch("Arquivos: 3 de 3 extraído(s)\nTempo: 4.5s", Path(r"C:\saida\c_audio.wav"))
        self.pump()
        self.assertTrue(card.result_card.winfo_ismapped())
        self.assertFalse(card.open_output_file_button.winfo_ismapped())
        self.assertTrue(card.open_output_folder_button.winfo_ismapped())
        self.assertEqual(card.result_title_var.get(), "Concluído — lote")

    def test_format_tool_result_card_adapts_stats_per_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src = tmp_dir / "origem.mp4"
            src.write_bytes(b"x" * 4096)
            out_mp4 = tmp_dir / "saida.mp4"
            out_mp4.write_bytes(b"y" * 2048)
            out_wav1 = tmp_dir / "a_audio.wav"
            out_wav1.write_bytes(b"z" * 1024)
            out_wav2 = tmp_dir / "b_audio.wav"
            out_wav2.write_bytes(b"z" * 1024)

            # Cortar
            self.panel.cut_input = src
            self.panel.worker_options = {"cut_start": "5", "cut_end": "20", "cut_mode": "SmartCut"}
            is_batch, _title, stats, primary, open_label = self.panel._format_tool_result_card(
                "cut", [out_mp4], 1.8, "libx264", True,
            )
            self.assertFalse(is_batch)
            self.assertEqual(primary, out_mp4)
            self.assertEqual(open_label, "Abrir vídeo")
            self.assertIn("Trecho: 0:15.000", stats)
            self.assertIn("Modo: SmartCut", stats)
            self.assertIn("Tamanho: 4 KB → 2 KB", stats)

            # Extrair lote
            self.panel.extract_inputs = [src, src]
            self.panel.worker_options = {"extract_extension": "wav", "extract_rate": "16000", "extract_channels": "1"}
            is_batch, title, stats, _primary, _label = self.panel._format_tool_result_card(
                "extract", [out_wav1, out_wav2], 3.2, "não aplicável", False,
            )
            self.assertTrue(is_batch)
            self.assertEqual(title, "Concluído — lote")
            self.assertIn("Arquivos: 2 de 2 extraído(s)", stats)
            self.assertIn("Formato: WAV", stats)

            # Girar metadados
            self.panel.rotate_input = src
            self.panel.worker_options = {"rotate_metadata": True, "rotate_crop": None}
            is_batch, _t, stats, _p, open_label = self.panel._format_tool_result_card(
                "rotate", [out_mp4], 0.5, "não aplicável", False,
            )
            self.assertFalse(is_batch)
            self.assertEqual(open_label, "Abrir vídeo")
            self.assertIn("Modo: Somente metadados", stats)

            # Juntar
            self.panel.join_inputs = [src, src, src]
            self.panel.worker_options = {"join_smart": True, "join_reencode": False}
            is_batch, _t, stats, _p, _l = self.panel._format_tool_result_card(
                "join", [out_mp4], 6.0, "h264_nvenc", True,
            )
            self.assertFalse(is_batch)
            self.assertIn("Clipes: 3 unido(s)", stats)
            self.assertIn("Modo: SmartJoin", stats)

            # Inserir áudio
            self.panel.insert_main_input = src
            self.panel.worker_options = {"insert_smart": False, "insert_reencode": True}
            is_batch, _t, stats, _p, open_label = self.panel._format_tool_result_card(
                "insert_audio", [out_wav1], 2.1, "não aplicável", False,
            )
            self.assertFalse(is_batch)
            self.assertEqual(open_label, "Abrir áudio")
            self.assertIn("Modo: Reencode Completo", stats)

            # Limpar áudio
            self.panel.clean_input = src
            self.panel.worker_options = {"clean_mode": "forte"}
            is_batch, _t, stats, _p, open_label = self.panel._format_tool_result_card(
                "clean", [out_wav1], 1.4, "não aplicável", False,
            )
            self.assertFalse(is_batch)
            self.assertEqual(open_label, "Abrir áudio")
            self.assertIn("Filtro: Forte", stats)

    def test_detailed_log_stats_and_join_visibility_in_tight_sidebar(self):
        from ffmpeg_tools_panel import MediaProfile

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_a = tmp_dir / "a.mp4"
            src_b = tmp_dir / "b.mp4"
            out_mp4 = tmp_dir / "videos_juntos.mp4"
            src_a.write_bytes(b"a" * 8192)
            src_b.write_bytes(b"b" * 4096)
            out_mp4.write_bytes(b"c" * 10240)

            profile = MediaProfile(
                duration=42.0, has_audio=True, width=1920, height=1080,
                fps="30", video_bitrate="4200 kb/s", audio_bitrate="128 kb/s",
                audio_rate=48000, audio_channels=2, audio_layout="stereo",
                has_video=True, video_codec="h264", audio_codec="aac",
            )

            # Juntar: estatísticas detalhadas para o log + quadro compacto na lateral
            self.panel.join_inputs = [src_a, src_b]
            self.panel.worker_options = {"join_smart": True, "join_reencode": False}
            payload = self.panel._format_tool_statistics(
                "join", [out_mp4], 4.2, "h264_nvenc", True, output_profile=profile,
            )
            log_stats = str(payload["log_stats"])
            card_stats = str(payload["card_stats"])
            self.assertIn("Clipes: 2 unido(s)", log_stats)
            self.assertIn("Tempo de processamento: 4.2s", log_stats)
            self.assertIn("Mídia processada:", log_stats)
            self.assertIn("Eficiência: 10.00x", log_stats)
            self.assertIn("Tamanho original (total): 12 KB", log_stats)
            self.assertIn("Tamanho final: 10 KB", log_stats)
            self.assertIn("Redução: 2 KB (-16.7%)", log_stats)
            self.assertIn("Saída real: 1920 × 1080", log_stats)
            self.assertIn("Modo: SmartJoin", log_stats)
            self.assertIn("Encoder: h264_nvenc", log_stats)
            self.assertIn("Tamanho: 12 KB → 10 KB", card_stats)

            # Todas as 6 ferramentas (incluindo Juntar com Avançado aberto) mantêm
            # o quadro verde visível mesmo com janela mais baixa.
            self.root.geometry("960x540+20+20")
            self.panel._select_ffmpeg_tool("Juntar áudios/vídeos")
            self.panel.join_advanced_var.set(True)
            self.panel._update_join_controls()
            self.panel._apply_tool_result_card(payload)
            self.pump()
            card = self.panel.tool_result_cards["join"]
            self.assertTrue(card.result_card.winfo_ismapped())
            self.assertGreater(card.result_card.winfo_height(), 40)

    def test_worker_wrapper_publishes_detailed_stats_to_log_and_card_for_all_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src = tmp_dir / "in.mp4"
            src.write_bytes(b"x" * 4096)
            out = tmp_dir / "out.mp4"
            out.write_bytes(b"y" * 2048)

            self.panel.cut_input = src
            self.panel.extract_inputs = [src]
            self.panel.rotate_input = src
            self.panel.join_inputs = [src, src]
            self.panel.insert_main_input = src
            self.panel.clean_input = src
            self.panel.worker_options = {
                "cut_start": "0", "cut_end": "10", "cut_mode": "SmartCut",
                "extract_extension": "wav", "extract_rate": "16000", "extract_channels": "1",
                "rotate_metadata": True, "rotate_crop": None,
                "join_smart": False, "join_reencode": True,
                "insert_smart": True, "insert_reencode": False,
                "clean_mode": "equilibrado",
            }

            expected_markers = {
                "Cortar": ("cut", "Modo: SmartCut"),
                "Extrair áudio": ("extract", "Formato: WAV"),
                "Girar vídeo": ("rotate", "Modo: Somente metadados"),
                "Juntar áudios/vídeos": ("join", "Clipes: 2 unido(s)"),
                "Inserir áudio": ("insert_audio", "Modo: Smart Insert"),
                "Limpar áudio": ("clean", "Filtro: Equilibrado"),
            }
            for tool_name, (tool_key, marker) in expected_markers.items():
                recorded: list[str] = []
                self.panel._worker_tool_name = tool_name
                self.panel._worker_candidate_outputs = [out]
                self.panel._worker_custom_summary = None
                self.panel.task_started_at = 0.0
                self.panel.worker_acceleration = VideoAcceleration("cpu", "CPU", "libx264")
                self.panel.worker_tool_uses_video_encoder = tool_key in ("cut", "join")
                self.panel.task_tracker = SimpleNamespace(success=lambda s, r=recorded: r.append(s), fail=lambda _e: None)
                with (
                    patch.object(self.panel, "_probe_output_profile_silent", return_value=None),
                    patch.object(self.panel, "_log_saved_output"),
                    patch.object(self.panel, "_set_status"),
                ):
                    self.panel._worker_wrapper(lambda: None)
                self.pump()
                self.assertEqual(len(recorded), 1, tool_name)
                self.assertIn(marker, recorded[0], tool_name)
                self.assertIn("Tamanho final:", recorded[0], tool_name)
                card = self.panel.tool_result_cards[tool_key]
                self.assertIn(marker, card.last_stats_text, tool_name)


if __name__ == "__main__":
    unittest.main()
