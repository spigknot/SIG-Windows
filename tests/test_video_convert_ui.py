"""Testes de contrato de UI Tk da subaba Converter Videos no FfmpegToolsPanel."""

from __future__ import annotations

import json
import sys
import threading
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import video_conversion as vc  # noqa: E402
from ffmpeg_tools_panel import FfmpegToolsPanel, VideoAcceleration  # noqa: E402
from sig_app import SigApp  # noqa: E402
from video_encoders import ENCODER_PATH_CPU, ENCODER_PATH_GPU, PATH_LABELS, catalog_options  # noqa: E402


def _descendants(widget):
    for child in widget.winfo_children():
        if isinstance(child, tk.Menu):
            continue
        yield child
        yield from _descendants(child)


class VideoConvertTabUiTests(unittest.TestCase):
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
        from tkinter import ttk
        parent = ttk.Frame(self.root, padding=14)
        parent.pack(fill="both", expand=True)
        self.patches = [
            patch.object(FfmpegToolsPanel, "_load_available_accelerations"),
            patch.object(FfmpegToolsPanel, "_offer_ffmpeg_recovery"),
            patch.object(FfmpegToolsPanel, "_show_video_thumbnail"),
            patch.object(FfmpegToolsPanel, "_request_waveform"),
            patch("video_convert_tab.VideoConvertTab._start_preview_keyframe_scan"),
        ]
        for p in self.patches:
            p.start()
        self.panel = FfmpegToolsPanel(parent, self.app)
        self.panel.available_encoder_options = catalog_options()
        self.panel.available_accelerations = [
            VideoAcceleration("nvenc", "NVENC (NVIDIA)", "h264_nvenc"),
            VideoAcceleration("cpu", "CPU", "libx264"),
        ]
        self.panel.aac_encoder_available = True
        self.ctrl = self.panel.convert_tab_controller
        self.pump()

    def tearDown(self):
        if hasattr(self, "panel"):
            self.panel.shutdown()
        if hasattr(self, "root"):
            self.root.destroy()
        for p in reversed(self.patches):
            p.stop()

    def pump(self):
        for _ in range(4):
            self.root.update_idletasks()
            self.root.update()
        self.assertEqual(self.errors, [])

    def _inject_meta(self, meta: vc.VideoMeta, name: str = "gravacao teste.mp4"):
        path = Path(r"C:\videos") / name
        self.ctrl._probe_generation += 1
        self.ctrl._on_probe_success(self.ctrl._probe_generation, path, meta)
        self.pump()
        return path

    def _inject_batch(self, items: list[tuple[str, vc.VideoMeta]]):
        paths = [Path(r"C:\videos") / name for name, _ in items]
        self.ctrl.source_metas = {p: meta for p, (_, meta) in zip(paths, items)}
        self.ctrl.probe_errors = {}
        self.ctrl.input_paths = list(paths)
        self.panel.convert_inputs = list(paths)
        self.ctrl.input_path = paths[0]
        self.panel.convert_input = paths[0]
        self.ctrl.source_meta = None
        self.ctrl._probe_generation += 1
        self.ctrl._finalize_batch_probe(self.ctrl._probe_generation)
        self.pump()
        return paths

    def test_invalid_process_count_blocks_snapshot_instead_of_falling_back(self):
        self.panel._select_ffmpeg_tool("Converter Vídeos")
        meta = vc.VideoMeta(1920, 1080, 0, "h264", None, "", 10_000)
        self._inject_batch([("um.mp4", meta), ("dois.mp4", meta)])
        entry = self.ctrl.parallel_segments_entry
        for text in ("abc", "3.5", "0", "-1", "65"):
            with self.subTest(text=text):
                entry.delete(0, "end")
                entry.insert(0, text)
                self.pump()
                self.assertIn("1–64", self.ctrl.parallel_count_error() or "")
                self.assertEqual(self.ctrl.parallel_feedback_var.get(), self.ctrl.parallel_count_error())
                self.assertTrue(entry.instate(["invalid"]))
                with self.assertRaisesRegex(ValueError, "1–64"):
                    self.ctrl.capture_worker_snapshot()
        entry.delete(0, "end")
        entry.insert(0, "64")
        self.pump()
        self.assertIsNone(self.ctrl.parallel_count_error())
        self.assertEqual(self.ctrl.capture_worker_snapshot()["convert_parallel_segments"], 64)
        entry.delete(0, "end")
        self.pump()
        self.assertIsNone(self.ctrl.capture_worker_snapshot()["convert_parallel_segments"])

    def test_automatic_strategy_uses_duration_threshold_and_can_be_restored(self):
        self.panel._select_ffmpeg_tool("Converter Vídeos")
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        with patch("video_convert_tab.physical_cpu_count", return_value=4):
            for duration, strategy in ((89_999, "Sequencial · 1 processo"), (90_000, "Por trechos · 3 processos")):
                with self.subTest(duration=duration):
                    self._inject_meta(vc.VideoMeta(1920, 1080, 0, "h264", duration_ms=duration))
                    self.ctrl.apply_preset(vc.Preset.SHARE)
                    self.pump()
                    self.assertIn("Padrão: " + strategy, self.ctrl.parallel_summary_var.get())
                    self.assertEqual(self.ctrl.parallel_var.get(), duration >= 90_000)
            self.ctrl.parallel_segments_entry.insert(0, "2")
            self.assertFalse(self.ctrl.parallel_auto_var.get())
            self.assertIn("Ativo: Por trechos · 2 processos", self.ctrl.parallel_summary_var.get())
            self.ctrl.parallel_check.invoke()  # Escolha manual: sequencial
            meta = vc.VideoMeta(1920, 1080, 0, "h264", duration_ms=120_000)
            self._inject_batch([("um.mp4", meta), ("dois.mp4", meta)])
            self.assertFalse(self.ctrl.capture_worker_snapshot()["convert_parallel_enabled"])
            self.assertEqual(self.ctrl.parallel_segments_entry.get(), "2")
            self.ctrl.parallel_auto_check.invoke()
            snap = self.ctrl.capture_worker_snapshot()
            self.assertTrue(snap["convert_parallel_by_files"])
            self.assertIsNone(snap["convert_parallel_segments"])

    def _open_threads_dialog(self):
        from tkinter import ttk

        self.assertTrue(self.ctrl.threads_button.winfo_ismapped())
        self.ctrl.threads_button.invoke()
        self.pump()
        dialog, = [ch for ch in self.root.winfo_children()
                   if isinstance(ch, tk.Toplevel) and ch.title() == "Ajustar threads"]
        entries = [ch for ch in _descendants(dialog) if isinstance(ch, ttk.Entry)]
        buttons = {ch.cget("text"): ch for ch in _descendants(dialog) if isinstance(ch, ttk.Button)}
        return dialog, entries, buttons

    def test_threads_dialog_saves_serializable_overrides_and_restores_defaults(self):
        self.panel._select_ffmpeg_tool("Converter Vídeos")
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        self._inject_meta(vc.VideoMeta(1920, 1080, 0, "h264", duration_ms=10_000))
        self.ctrl.apply_preset(vc.Preset.SHARE)
        self.pump()
        self.assertFalse(self.ctrl.parallel_var.get())
        self.assertIn("CPU libx264: -threads entrada auto · saída auto · -filter_threads auto",
                      self.ctrl.parallel_summary_var.get())
        dialog, (decoder, encoder, _filters), buttons = self._open_threads_dialog()
        decoder.insert(0, "texto")
        buttons["Salvar"].invoke()
        self.assertTrue(dialog.winfo_exists())
        self.assertTrue(decoder.instate(["invalid"]))
        self.assertEqual(self.ctrl.capture_worker_snapshot()["convert_threads"],
                         {"decoder": None, "encoder": None, "filters": None})
        decoder.delete(0, "end")
        decoder.insert(0, "0")
        encoder.insert(0, "4")
        buttons["Salvar"].invoke()
        self.pump()
        self.assertFalse(dialog.winfo_exists())
        self.assertTrue(self.ctrl.parallel_auto_var.get())
        self.assertIn("Ativo: Sequencial", self.ctrl.parallel_summary_var.get())
        self.assertIn("-threads entrada auto · saída 4", self.ctrl.parallel_summary_var.get())
        self.assertEqual(json.loads(json.dumps(self.ctrl.capture_worker_snapshot()))["convert_threads"],
                         {"decoder": 0, "encoder": 4, "filters": None})
        _dialog, entries, buttons = self._open_threads_dialog()
        self.assertEqual([entry.get() for entry in entries], ["0", "4", ""])
        buttons["Restaurar padrões"].invoke()
        self.assertEqual([entry.get() for entry in entries], ["", "", ""])
        buttons["Salvar"].invoke()
        self.pump()
        self.assertEqual(self.ctrl.capture_worker_snapshot()["convert_threads"],
                         {"decoder": None, "encoder": None, "filters": None})
        self.assertNotIn("Ativo:", self.ctrl.parallel_summary_var.get())

    def test_batch_encoder_label_and_log_consider_each_item_duration_and_dimensions(self):
        self.panel._select_ffmpeg_tool("Converter Vídeos")
        self.panel.available_encoder_options = [
            option for option in catalog_options()
            if option.encoder in ("h264_nvenc", "hevc_nvenc", "libx264", "libx265")
        ]
        short = vc.VideoMeta(1920, 1080, 0, "h264", 1, "aac", 2_000, 10_000_000, 4_000_000, 128_000, 60.0)
        long = vc.VideoMeta(1920, 1080, 0, "h264", 1, "aac", 10_000, 50_000_000, 4_000_000, 128_000, 60.0)
        self._inject_batch([("curto.mp4", short), ("longo.mp4", long)])
        self.ctrl.apply_preset(vc.Preset.BALANCED)
        self.pump()

        choices = self.ctrl.task_encoder_choices()
        self.assertEqual([choice.option.encoder for choice in choices], ["libx264", "h264_nvenc"])

        logs: list[str] = []
        self.panel._log_encoder_choice = logs.append
        resolved = self.panel._resolve_task_encoder("Converter Vídeos")
        self.assertIsNotNone(resolved)
        joined = "\n".join(logs)
        self.assertIn("libx264", joined)
        self.assertIn("h264_nvenc", joined)

        self.panel._refresh_effective_encoder_label()
        self.pump()
        label_text = self.panel.encoder_effective_var.get()
        self.assertIn("libx264", label_text)
        self.assertIn("h264_nvenc", label_text)

    def test_tiny_video_with_only_nvenc_does_not_crash_and_reports_unavailable(self):
        self.panel._select_ffmpeg_tool("Converter Vídeos")
        self.panel.available_encoder_options = [
            option for option in catalog_options()
            if option.encoder in ("h264_nvenc", "hevc_nvenc")
        ]
        meta = vc.VideoMeta(128, 128, 0, "h264", 1, "aac", 10_000, 1_000_000, 500_000, 128_000, 30.0)
        self._inject_meta(meta, "minimo.mp4")
        self.ctrl._set_custom_config(vc.ConversionConfig(codec=vc.Codec.H264, fps=24, audio=vc.AudioMode.NONE))
        self.pump()

        self.assertEqual(self.ctrl.task_encoder_choices(), [])
        self.panel._refresh_effective_encoder_label()
        self.pump()
        logs: list[str] = []
        self.panel._log_encoder_choice = logs.append
        self.assertIsNone(self.panel._resolve_task_encoder("Converter Vídeos"))
        self.assertTrue(any("Nenhum encoder" in line for line in logs), logs)

    def test_tab_exists_and_switches_encoder_bar_cleanly(self):
        self.assertIn("Converter Vídeos", self.panel.ffmpeg_tab_buttons)
        self.assertEqual(self.panel.ffmpeg_tab_buttons["Converter Vídeos"].cget("text"), "Converter")
        self.assertEqual(
            list(self.panel.ffmpeg_tab_buttons),
            ["Cortar", "Extrair áudio", "Girar vídeo", "Juntar áudios/vídeos",
             "Inserir áudio", "Converter Vídeos", "Limpar áudio"],
        )

        self.panel._select_ffmpeg_tool("Converter Vídeos")
        self.pump()
        self.assertEqual(self.panel.active_tool_var.get(), "Converter Vídeos")
        self.assertEqual(self.panel.quality_label.winfo_manager(), "")
        self.assertEqual(self.panel.speed_label.winfo_manager(), "")
        self.assertEqual(str(self.panel.acceleration_combo.cget("state")), "readonly")

        self.panel._select_ffmpeg_tool("Cortar")
        self.pump()
        self.assertEqual(self.panel.speed_label.winfo_manager(), "pack")

    def test_layout_sidebar_info_inline_controls_advanced_and_no_command_preview(self):
        self.panel._select_ffmpeg_tool("Converter Vídeos")
        meta = vc.VideoMeta(
            1024, 768, 0, "h264", 1, "aac", 332_000, 128_000_000, 3_200_000, 128_000, 30.0,
            format_name="mov,mp4,m4a",
        )
        self._inject_meta(meta, "video_original.mp4")

        # Sem pre-visualizacao de comandos FFmpeg e sem aviso da 1a faixa nem expansor de detalhes
        self.assertFalse(hasattr(self.ctrl, "command_card"))
        self.assertFalse(hasattr(self.ctrl, "command_text"))
        self.assertFalse(hasattr(self.ctrl, "tracks_note_label"))
        self.assertFalse(hasattr(self.ctrl, "details_toggle_label"))

        # Informacoes compactas sempre visiveis no painel esquerdo, abaixo do botao e acima dos presets
        self.assertTrue(self.ctrl.source_title_label.winfo_ismapped())
        self.assertTrue(self.ctrl.source_info_label.winfo_ismapped())
        self.assertEqual(self.ctrl.source_title_var.get(), "video_original.mp4")
        info_txt = self.ctrl.source_info_var.get()
        for expected in (
            "Tamanho: 128 MB",
            "Duração: 00:05:32",
            "Resolução: 1024 × 768 (1,33:1)",
            "FPS: 30",
            "Bitrate: 3,2 Mbps",
            "Codec: H.264",
            "Áudio: AAC, 128 kbps",
            "Formato: MP4",
        ):
            self.assertIn(expected, info_txt)

        self.assertLess(
            self.ctrl.select_button.winfo_rooty(),
            self.ctrl.source_title_label.winfo_rooty(),
        )
        self.assertLess(
            self.ctrl.source_info_label.winfo_rooty(),
            self.ctrl.preset_buttons[vc.Preset.CURRENT].winfo_rooty(),
        )

        # Player na area direita, identico ao Juntar Videos (a direita do painel lateral)
        self.assertTrue(self.ctrl.single_view.winfo_ismapped())
        self.assertFalse(self.ctrl.batch_view.winfo_ismapped())
        self.assertTrue(self.ctrl.convert_preview.winfo_ismapped())
        self.assertTrue(self.ctrl.convert_play_button.winfo_ismapped())
        self.assertTrue(self.ctrl.convert_timeline.winfo_ismapped())
        self.assertFalse(self.ctrl.convert_timeline.select_range)
        self.assertLessEqual(
            self.ctrl.sidebar.winfo_rootx() + self.ctrl.sidebar.winfo_width(),
            self.ctrl.convert_preview.winfo_rootx(),
        )
        self.assertIn("convert", self.panel.tool_preview_contexts)

        # Labels curtos e na mesma linha horizontal que os seletores
        self.assertEqual(self.ctrl.resolution_label.cget("text"), "Resolução")
        self.assertEqual(self.ctrl.fps_label.cget("text"), "FPS")
        self.assertAlmostEqual(
            self.ctrl.resolution_label.winfo_rooty(),
            self.ctrl.resolution_combo.winfo_rooty(),
            delta=6,
        )
        self.assertAlmostEqual(
            self.ctrl.fps_label.winfo_rooty(),
            self.ctrl.fps_combo.winfo_rooty(),
            delta=6,
        )

        # Configuracoes avancadas: titulo centralizado, sempre visiveis no painel lateral
        self.assertEqual(self.ctrl.advanced_title_label.cget("text"), "Configurações avançadas")
        self.assertEqual(self.ctrl.advanced_card.winfo_manager(), "pack")
        self.assertTrue(str(self.ctrl.advanced_card).startswith(str(self.ctrl.sidebar) + "."))
        for lbl, combo, text in (
            (self.ctrl.bitrate_label, self.ctrl.bitrate_combo, "Bitrate"),
            (self.ctrl.codec_label, self.ctrl.codec_combo, "Codec"),
            (self.ctrl.audio_label, self.ctrl.audio_combo, "Áudio"),
            (self.ctrl.speed_label, self.ctrl.speed_combo, "Velocidade"),
        ):
            self.assertEqual(lbl.cget("text"), text)
            self.assertAlmostEqual(lbl.winfo_rooty(), combo.winfo_rooty(), delta=6)

        # Aplicar preset Compartilhar -> estimativa só com Tamanho + Economia
        self.ctrl.apply_preset(vc.Preset.SHARE)
        self.pump()
        est_txt = self.ctrl.estimate_var.get()
        self.assertIn("Economia:", est_txt)
        self.assertNotIn("Economia estimada:", est_txt)
        self.assertNotIn("Bitrate:", est_txt)
        self.assertNotIn("Modo:", est_txt)
        self.assertEqual(len([ln for ln in est_txt.splitlines() if ln.strip()]), 2)

        # Paralelismo com Trechos inline na mesma linha, a direita do checkbox
        self.assertEqual(self.ctrl.parallel_check.cget("text"), "Paralelismo")
        self.assertEqual(self.ctrl.parallel_by_files_check.cget("text"), "Paralelismo por arquivos")
        if not self.ctrl.parallel_var.get():
            self.ctrl.parallel_check.invoke()
            self.pump()
        self.assertEqual(self.ctrl.parallel_segments_frame.winfo_manager(), "pack")
        # No modo individual (1 arquivo), Paralelismo por arquivos NAO deve aparecer
        self.assertEqual(self.ctrl.parallel_by_files_row.winfo_manager(), "")
        self.assertEqual(self.ctrl.parallel_count_label_var.get(), "Trechos")
        self.assertAlmostEqual(
            self.ctrl.parallel_check.winfo_rooty(),
            self.ctrl.parallel_segments_entry.winfo_rooty(),
            delta=8,
        )
        self.ctrl.parallel_check.invoke()
        self.pump()

        # Trocar encoder global para CPU mantém só Tamanho + Economia
        self.panel.acceleration_var.set(PATH_LABELS[ENCODER_PATH_CPU])
        self.panel._on_encoder_path_changed()
        self.pump()
        est_cpu = self.ctrl.estimate_var.get()
        self.assertIn("Economia:", est_cpu)
        self.assertEqual(len([ln for ln in est_cpu.splitlines() if ln.strip()]), 2)

        # Quadro verde de conclusão fica ancorado no bottom da lateral esquerda
        self.ctrl._show_result(
            Path(r"C:\saida\gravacao teste_convertido.mp4"),
            "Tempo de processamento: 00:00:03.000\nTamanho convertido: 12 MB\nRedução percentual: 80%",
        )
        self.pump()
        self.assertTrue(self.ctrl.result_card.winfo_ismapped())
        self.assertEqual(str(self.ctrl.result_card.master), str(self.ctrl.result_pin))
        self.assertEqual(str(self.ctrl.result_pin.master), str(self.ctrl.sidebar))
        self.assertEqual(self.ctrl.result_pin.pack_info().get("side"), "bottom")
        # No individual ha os dois botoes (Abrir video + Abrir pasta)
        self.assertTrue(self.ctrl.open_output_file_button.winfo_ismapped())
        self.assertTrue(self.ctrl.open_output_folder_button.winfo_ismapped())

        # No batch o quadro verde mostra so Abrir pasta (sem Abrir video)
        self.ctrl._show_batch_result("Lote concluído: 2 de 2 convertido(s)", None)
        self.pump()
        self.assertTrue(self.ctrl.result_card.winfo_ismapped())
        self.assertFalse(self.ctrl.open_output_file_button.winfo_ismapped())
        self.assertTrue(self.ctrl.open_output_folder_button.winfo_ismapped())
        # Voltando ao individual, Abrir video reaparece
        self.ctrl._show_result(
            Path(r"C:\saida\gravacao teste_convertido.mp4"),
            "Tempo de processamento: 00:00:03.000",
        )
        self.pump()
        self.assertTrue(self.ctrl.open_output_file_button.winfo_ismapped())

    def test_batch_mode_transitions_and_consolidated_ui_and_json_snapshot(self):
        self.panel._select_ffmpeg_tool("Converter Vídeos")
        v1 = vc.VideoMeta(1920, 1080, 0, "h264", 1, "aac", 60_000, 60_000_000, 8_000_000, 128_000, 60.0)
        v2 = vc.VideoMeta(1920, 1080, 0, "h264", 1, "aac", 30_000, 30_000_000, 6_000_000, 128_000, 30.0, rotation=90)
        v3 = vc.VideoMeta(854, 480, 0, "vp9", 1, "opus", 20_000, 10_000_000, 2_000_000, 96_000, 24.0)

        # 1. Entra em modo individual com 1 video -> player ativo
        self._inject_meta(v1, "um.mp4")
        self.assertFalse(self.ctrl.is_batch_mode)
        self.assertTrue(self.ctrl.single_view.winfo_ismapped())
        self.assertIn("convert", self.panel.tool_preview_contexts)

        # 2. Entra em modo batch com 3 videos -> oculta/libera player, mostra fila e resumo consolidado
        paths = self._inject_batch([("land.mp4", v1), ("port.mp4", v2), ("small.mkv", v3)])
        self.assertTrue(self.ctrl.is_batch_mode)
        self.assertFalse(self.ctrl.single_view.winfo_ismapped())
        self.assertTrue(self.ctrl.batch_view.winfo_ismapped())
        self.assertNotIn("convert", self.panel.tool_preview_contexts)

        info = self.ctrl.source_info_var.get()
        self.assertIn("Vídeos selecionados: 3", info)
        self.assertIn("Duração total: 00:01:50", info)
        self.assertIn("Tamanho total: 100 MB", info)
        self.assertEqual(len(self.ctrl.batch_tree.get_children()), 3)

        # Aplicar Equilibrado (ate 720p, ate 30fps) -> estimativa consolidada e adaptacoes na tabela
        self.ctrl.apply_preset(vc.Preset.BALANCED)
        self.pump()
        batch_est = self.ctrl.estimate_var.get()
        self.assertIn("Economia:", batch_est)
        self.assertNotIn("Modo:", batch_est)
        self.assertNotIn("Bitrate:", batch_est)
        self.assertEqual(len([ln for ln in batch_est.splitlines() if ln.strip()]), 2)
        # small.mkv tem 480p 24fps + opus -> aparece como Adaptado na tabela
        row_small = self.ctrl._batch_row_by_key[str(paths[2])]
        self.assertEqual(self.ctrl.batch_tree.item(row_small, "values")[3], "Adaptado")

        # Dois ou mais vídeos válidos -> modo por arquivos sem clicar em nada.
        self.assertTrue(self.ctrl.parallel_var.get(), "o padrão do lote deve ligar o paralelismo")
        self.assertEqual(self.ctrl.parallel_by_files_row.winfo_manager(), "grid")
        self.assertEqual(self.ctrl.parallel_count_label_var.get(), "Arquivos")
        self.assertTrue(self.ctrl.capture_worker_snapshot()["convert_parallel_by_files"])
        self.assertIsNone(self.ctrl.capture_worker_snapshot()["convert_parallel_segments"])

        self.ctrl.parallel_check.invoke()
        self.pump()
        self.assertEqual(self.ctrl.parallel_by_files_row.winfo_manager(), "")
        self.assertFalse(self.ctrl.parallel_by_files_var.get())
        self.ctrl.parallel_check.invoke()
        self.pump()
        self.assertEqual(self.ctrl.parallel_count_label_var.get(), "Trechos")
        self.ctrl.parallel_by_files_check.invoke()
        self.ctrl.parallel_segments_entry.insert(0, "3")
        self.pump()
        self.assertEqual(self.ctrl.parallel_count_label_var.get(), "Arquivos")

        # Snapshot do lote e 100% JSON serializavel e carrega paralelismo por arquivos + numero
        snap = self.ctrl.capture_worker_snapshot()
        dumped = json.dumps(snap)
        self.assertIn("convert_inputs", dumped)
        self.assertEqual(len(snap["convert_inputs"]), 3)
        self.assertTrue(snap["convert_parallel_enabled"])
        self.assertTrue(snap["convert_parallel_by_files"])
        self.assertEqual(snap["convert_parallel_segments"], 3)

        # 3. Remover 2 videos deixando apenas 1 -> transita automaticamente para modo individual e oculta by_files
        row_0 = self.ctrl._batch_row_by_key[str(paths[0])]
        row_1 = self.ctrl._batch_row_by_key[str(paths[1])]
        self.ctrl.batch_tree.selection_set((row_0, row_1))
        self.ctrl.remove_selected_videos()
        self.pump()
        self.assertFalse(self.ctrl.is_batch_mode)
        self.assertTrue(self.ctrl.single_view.winfo_ismapped())
        self.assertEqual(self.ctrl.parallel_by_files_row.winfo_manager(), "")
        self.assertFalse(self.ctrl.current_parallel_config().by_files)
        self.ctrl.parallel_var.set(False)
        self.ctrl.parallel_by_files_var.set(False)
        self.ctrl.parallel_segments_var.set("")
        self.ctrl._on_parallel_changed()
        self.pump()
        self.assertFalse(self.ctrl.batch_view.winfo_ismapped())
        self.assertEqual(self.ctrl.source_title_var.get(), "small.mkv")
        self.assertIn("convert", self.panel.tool_preview_contexts)

        # 4. Limpar -> volta ao estado vazio
        self.ctrl.clear_videos()
        self.pump()
        self.assertIsNone(self.ctrl.input_path)
        self.assertEqual(self.ctrl.source_info_var.get(), "Nenhum vídeo selecionado.")

    def _run_in_mainloop_until_not_probing(self, trigger, timeout_s: float = 5.0) -> None:
        import time

        deadline = time.monotonic() + timeout_s

        def poll() -> None:
            if not self.ctrl.probing or time.monotonic() >= deadline:
                self.root.quit()
            else:
                self.root.after(15, poll)

        def start() -> None:
            trigger()
            self.root.after(15, poll)

        self.root.after(0, start)
        self.root.mainloop()
        self.pump()

    def test_load_videos_probes_multiple_files_and_finishes(self):
        # Vacina: selecionar 2+ arquivos usava concurrent.futures sem import no modulo,
        # derrubando a thread de sondagem silenciosamente e travando em "Lendo metadados".
        self.panel._select_ffmpeg_tool("Converter Vídeos")
        p1 = Path(r"C:\videos\lote_1.mp4")
        p2 = Path(r"C:\videos\lote_2.mp4")
        metas = {
            p1: vc.VideoMeta(1920, 1080, 0, "h264", 1, "aac", 12_000, 2_500_000, 1_500_000, 128_000, 30.0, format_name="mp4"),
            p2: vc.VideoMeta(1280, 720, 0, "h264", 1, "aac", 8_000, 1_100_000, 900_000, 128_000, 30.0, format_name="mp4"),
        }
        with patch.object(self.ctrl, "probe_video_metadata", side_effect=lambda p: metas[p]):
            self._run_in_mainloop_until_not_probing(lambda: self.ctrl.load_videos([p1, p2]))
        self.assertFalse(self.ctrl.probing)
        self.assertEqual(set(self.ctrl.source_metas.keys()), {p1, p2})
        self.assertEqual(self.ctrl.probe_errors, {})
        self.assertIsNotNone(self.ctrl.config)
        self.assertEqual(self.ctrl.batch_progress_text_var.get(), "")
        self.assertEqual(len(self.ctrl.batch_tree.get_children()), 2)

    def test_load_videos_unexpected_executor_error_does_not_hang_probing(self):
        self.panel._select_ffmpeg_tool("Converter Vídeos")
        p1 = Path(r"C:\videos\erro_1.mp4")
        p2 = Path(r"C:\videos\erro_2.mp4")
        with patch("video_convert_tab.concurrent.futures.ThreadPoolExecutor", side_effect=RuntimeError("falha pool")):
            self._run_in_mainloop_until_not_probing(lambda: self.ctrl.load_videos([p1, p2]))
        self.assertFalse(self.ctrl.probing)
        self.assertEqual(set(self.ctrl.probe_errors.keys()), {p1, p2})
        for err in self.ctrl.probe_errors.values():
            self.assertIn("falha pool", err)
        self.assertEqual(self.ctrl.batch_progress_text_var.get(), "")

    def test_recovery_offer_runs_when_tab_maps_not_at_startup(self):
        offer = self.panel._offer_ffmpeg_recovery
        offer.reset_mock()
        self.root.update()
        offer.assert_not_called()
        self.panel.parent.pack_forget()
        self.root.update()
        self.panel.parent.pack(fill="both", expand=True)
        self.root.update()
        offer.assert_called_once_with()
        self.panel._on_ffmpeg_tab_opened()
        offer.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
