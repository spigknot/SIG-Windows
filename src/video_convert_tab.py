"""Subaba 'Converter Videos' integrada ao painel FFmpeg do SIG Windows.

Responsabilidade unica: UI desktop nativa (painel esquerdo compacto com
informacoes da midia, presets, configuracoes alinhadas horizontalmente,
avancadas expansiveis inline e estimativa; area direita com player identico ao
de Juntar Videos no modo individual e fila de lote no modo batch) e
orquestracao da sondagem, conversao individual/lote sequencial ou paralela com
fallback automatico para CPU, validacao MP4 e estatisticas finais.

Regras puras: video_conversion.py. Catalogo de encoders: video_encoders.py.
"""

from __future__ import annotations

import concurrent.futures
import errno
import json
import os
import queue
import re
import subprocess
import threading
import time
import uuid
import webbrowser
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path
from tkinter import (
    BOTH,
    BOTTOM,
    BooleanVar,
    Canvas,
    IntVar,
    LEFT,
    RIGHT,
    StringVar,
    Toplevel,
    X,
    Y,
    filedialog,
    messagebox,
    ttk,
)
from typing import TYPE_CHECKING, Any

from app_env import physical_cpu_count
from domain_models import Cancelled
from media_probe import stop_process
from ui_widgets import create_info_marker, create_tooltip
import video_conversion as vc
from video_conversion_queue import run_adaptive_queue
from video_encoders import (
    ENCODER_ADVANCED_AUTO,
    ENCODER_PATH_GPU,
    options_from_tuples,
)

if TYPE_CHECKING:
    from ffmpeg_tools_panel import FfmpegToolsPanel, MediaProfile


VIDEO_DIALOG_FILETYPES = [
    (
        "Vídeos",
        "*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.3gp *.3g2 *.ts *.mts *.m2ts *.flv *.wmv *.mpg *.mpeg",
    ),
    ("Todos os arquivos", "*.*"),
]

FFPROBE_METADATA_ENTRIES = (
    "format=format_name,duration,size,bit_rate:"
    "stream=index,codec_type,codec_name,width,height,duration,bit_rate,"
    "avg_frame_rate,r_frame_rate,sample_aspect_ratio,sample_rate,channels,pix_fmt:"
    "stream_disposition=attached_pic:"
    "stream_tags=rotate:"
    "stream_side_data=rotation"
)

# Limites de sondas de metadados/keyframes (o cancelamento por geração atua antes).
MEDIA_PROBE_TIMEOUT_SECONDS = 30.0
KEYFRAME_SCAN_TIMEOUT_SECONDS = 120.0
UI_QUEUE_POLL_MS = 30
UI_QUEUE_TICK_SECONDS = 0.012
UI_QUEUE_CONTINUE_MS = 1

_CUSTOM_BITRATE_OPTION = "Digitar valor em kbps…"
_LABEL_COL_WIDTH = 64

_RESOURCE_ERRORS = (
    "session limit", "too many concurrent sessions", "no free encode session",
    "out of memory", "cuda_error_out_of_memory", "cannot allocate memory", "not enough memory",
    "insufficient memory", "resource temporarily unavailable", "insufficient system resources",
    "failed to create thread", "pthread_create failed", "amf_out_of_memory",
    "mfx_err_memory_alloc", "mfx_err_device_busy", "device is busy", "device or resource busy",
)
_TERMINAL_ERRORS = (
    "no space left on device", "disk is full", "permission denied", "access is denied",
    "no such file or directory", "file not found", "invalid data found when processing input",
    "moov atom not found", "unrecognized option", "option not found", "framenumthreads",
    "invalid frame thread count",
)
# 0xC0000005 ocorreu no lote NVENC do benchmark e não se repetiu em duas retentativas.
_RETRYABLE_EXIT_CODES = {0xC0000005, 0xC0000017, 0xC000009A}
_RETRYABLE_WINERRORS = {8, 14, 1450, 1455, 1816}


def _conversion_error_line(error: Exception) -> str:
    lines = str(error).strip().splitlines()
    return lines[0][:180] if lines else "erro desconhecido"


class _ConversionProcessError(RuntimeError):
    """Preserva código e diagnóstico; não confunde o erro inicial com o do muxer."""

    def __init__(self, returncode: int, diagnostics: str) -> None:
        self.returncode = returncode
        self.diagnostics = diagnostics
        lines = [line.strip() for line in diagnostics.splitlines() if line.strip()]
        for markers in (_TERMINAL_ERRORS, _RESOURCE_ERRORS):
            cause = next((line for line in lines if any(token in line.lower() for token in markers)), None)
            if cause:
                break
        else:
            cause = lines[0] if lines else f"FFmpeg retornou código {returncode}"
        super().__init__(cause)


def _is_terminal_conversion_failure(error: Exception) -> bool:
    if isinstance(error, OSError) and error.errno in (errno.EACCES, errno.EPERM, errno.ENOSPC, errno.ENOENT):
        return True
    detail = getattr(error, "diagnostics", str(error)).lower()
    return any(token in detail for token in _TERMINAL_ERRORS)


def _is_retryable_conversion_failure(error: Exception) -> bool:
    if _is_terminal_conversion_failure(error):
        return False
    if isinstance(error, MemoryError):
        return True
    if isinstance(error, OSError):
        return error.errno in (errno.EAGAIN, errno.ENOMEM) or getattr(error, "winerror", None) in _RETRYABLE_WINERRORS
    detail = getattr(error, "diagnostics", str(error)).lower()
    if isinstance(error, _ConversionProcessError) and (error.returncode & 0xFFFFFFFF) in _RETRYABLE_EXIT_CODES:
        return True
    return isinstance(error, RuntimeError) and any(token in detail for token in _RESOURCE_ERRORS)


def _is_hardware_conversion_failure(error: Exception, encoder: str | None) -> bool:
    if not vc.is_hardware_encoder(encoder) or not isinstance(error, RuntimeError) or _is_terminal_conversion_failure(error):
        return False
    detail = getattr(error, "diagnostics", str(error)).lower()
    if _is_retryable_conversion_failure(error):
        return True
    return any(token in detail for token in (
        "openencodesessionex failed", "initializeencoder failed", "no capable devices", "no nvenc capable devices",
        "cannot load nvcuda", "cannot load nvencodeapi", "cannot init cuda", "cuda_error_",
        "device setup failed", "device lost", "mfx_err_", "amf_fail", "failed to initialise amf",
        "error initializing an internal mfx", "error initializing a mfx", "failed to initialise qsv",
        "error initializing the encoder", "minimum supported", "frame dimension",
    ))


def _safe_retry_thread_settings(encoder: str, cpu_count: int) -> vc.ThreadSettings:
    budget = max(1, min(4, cpu_count))
    return vc.ThreadSettings(budget, None if vc.is_hardware_encoder(encoder) else budget, 1)


class _SegmentQueueFailure(RuntimeError):
    def __init__(self, cause: Exception, retry_count: int, worker_limit: int, initial_workers: int) -> None:
        super().__init__(_conversion_error_line(cause))
        self.cause = cause
        self.retry_count = retry_count
        self.worker_limit = worker_limit
        self.initial_workers = initial_workers


@dataclass(frozen=True)
class _BatchConversionItem:
    index: int
    source: Path
    task_label: str
    meta: vc.VideoMeta
    config: vc.ConversionConfig
    notes: tuple[str, ...]
    output: Path
    staged: Path
    encoder: str | None

    @property
    def key(self) -> str:
        return str(self.source)


def _media_profile_from_meta(meta: vc.VideoMeta) -> "MediaProfile":
    """Converte VideoMeta sondado em MediaProfile para alimentar o player nativo."""
    from ffmpeg_tools_panel import MediaProfile

    duration = (meta.duration_ms / 1000.0) if (meta.duration_ms and meta.duration_ms > 0) else 0.0
    fps_str = f"{meta.fps:.6g}" if (meta.fps and meta.fps > 0) else "30"
    video_br = f"{max(1, meta.video_bps // 1000)}k" if (meta.video_bps and meta.video_bps > 0) else ""
    audio_br = f"{max(1, meta.audio_bps // 1000)}k" if (meta.audio_bps and meta.audio_bps > 0) else "128k"
    channels = int(meta.audio_channels or 2)
    layout = "mono" if channels == 1 else "stereo"
    sar = f"{meta.sar:.6g}:1" if (meta.sar and abs(meta.sar - 1.0) > 1e-4) else "1:1"
    return MediaProfile(
        duration=duration,
        has_audio=meta.audio_index is not None,
        width=meta.width,
        height=meta.height,
        fps=fps_str,
        video_bitrate=video_br,
        audio_bitrate=audio_br,
        audio_rate=int(meta.audio_rate or 48000),
        audio_channels=channels,
        audio_layout=layout,
        has_video=True,
        rotation=int(meta.rotation or 0),
        audio_codec=meta.audio_codec or "",
        video_codec=meta.video_codec or "",
        pix_fmt=meta.pix_fmt or "",
        sar=sar,
        audio_streams=1 if meta.audio_index is not None else 0,
    )


class VideoConvertTab:
    """Controlador e UI da subaba Converter Videos dentro do FfmpegToolsPanel."""

    def __init__(self, panel: "FfmpegToolsPanel", sidebar: ttk.Frame, workspace: ttk.Frame) -> None:
        self.panel = panel
        self.root = panel.root
        self.tk = panel.tk
        self.sidebar = sidebar
        self.workspace = workspace

        # Estado das midias (suporta 0, 1 [individual] ou N [batch])
        self.input_paths: list[Path] = []
        self.source_metas: dict[Path, vc.VideoMeta] = {}
        self.probe_errors: dict[Path, str] = {}
        self.input_path: Path | None = None
        self.source_meta: vc.VideoMeta | None = None
        self.config: vc.ConversionConfig | None = None
        self.active_preset: vc.Preset | None = vc.Preset.CURRENT
        self.probing = False
        self._closed = False
        self._probe_generation = 0
        self._probe_lock = threading.Lock()
        self._probe_processes: set[subprocess.Popen] = set()
        self._batch_probe_pool: concurrent.futures.ThreadPoolExecutor | None = None
        self._batch_probe_futures: list[concurrent.futures.Future] = []
        self._keyframe_generation = 0
        self._cached_keyframes_ms: list[int] | None = None
        self._keyframes_scanned = False
        self._keyframe_process: subprocess.Popen | None = None
        self._keyframe_lock = threading.Lock()
        self._ui_queue: queue.Queue = queue.Queue()
        self._ui_poll_after_id = None
        self._ui_queue_lock = threading.Lock()
        self._ui_pending_progress: dict[object, dict] = {}

        self.last_output_path: Path | None = None
        self.last_stats_text: str = ""
        self._batch_outputs: dict[str, Path] = {}
        self._batch_errors: dict[str, str] = {}
        self._batch_row_by_key: dict[str, str] = {}
        self._batch_item_meta_text: dict[str, str] = {}
        self._batch_plan: vc.BatchEstimate | None = None
        self._config_error: str | None = None
        self._syncing_combos = False
        self._active_view_mode: str = ""  # "single" ou "batch"

        # Variaveis Tk
        self.input_var = StringVar(master=self.root, value="Nenhum vídeo selecionado")
        self.source_title_var = StringVar(master=self.root, value="")
        self.source_info_var = StringVar(master=self.root, value="Nenhum vídeo selecionado.")
        self.resolution_var = StringVar(master=self.root, value="")
        self.fps_var = StringVar(master=self.root, value="")
        self.bitrate_var = StringVar(master=self.root, value="")
        self.codec_var = StringVar(master=self.root, value="")
        self.audio_var = StringVar(master=self.root, value="")
        self.speed_var = StringVar(master=self.root, value="")
        self.parallel_auto_var = BooleanVar(master=self.root, value=True)
        self.parallel_var = BooleanVar(master=self.root, value=False)
        self.parallel_by_files_var = BooleanVar(master=self.root, value=False)
        self.parallel_segments_var = StringVar(master=self.root, value="")
        self._resetting_parallel_count = False
        self._thread_overrides = vc.ThreadOverrides()
        self.parallel_count_label_var = StringVar(master=self.root, value="Trechos")
        self.parallel_summary_var = StringVar(master=self.root, value="")
        self.parallel_feedback_var = StringVar(master=self.root, value="")
        self.estimate_var = StringVar(
            master=self.root,
            value="Selecione um vídeo para visualizar a estimativa.",
        )
        self.result_title_var = StringVar(master=self.root, value="Concluído")
        self.result_stats_var = StringVar(master=self.root, value="")
        self.convert_current_var = StringVar(master=self.root, value="0:00")
        self.batch_header_var = StringVar(master=self.root, value="Fila de conversão")
        self.batch_detail_var = StringVar(master=self.root, value="")
        self.batch_progress_var = IntVar(master=self.root, value=0)
        self.batch_progress_text_var = StringVar(master=self.root, value="")

        # Opcoes dinamicas nos seletores
        self._resolution_choices: list[vc.Resolution] = []
        self._batch_resolution_choices: list[int | None] = []
        self._fps_choices: list[int | None] = []
        self._bitrate_choices: list[int | None] = []
        self._codec_choices: list[vc.Codec] = []
        self._audio_choices: list[vc.AudioMode] = []
        self._speed_choices: list[vc.Speed] = list(vc.Speed)

        self._build_sidebar()
        self._build_workspace()
        self.render()
        self._ensure_ui_poll()

    @property
    def is_batch_mode(self) -> bool:
        return len(self.input_paths) >= 2

    def _valid_batch_items(self) -> list[tuple[Path, vc.VideoMeta]]:
        return [(p, self.source_metas[p]) for p in self.input_paths if p in self.source_metas]

    # -----------------------------------------------------------------------
    # Construcao da UI desktop (painel esquerdo compacto + workspace direito)
    # -----------------------------------------------------------------------

    def _build_sidebar(self) -> None:
        # Container rolavel acima da area de pasta de saida (output fica em side=BOTTOM).
        # A scrollbar so aparece quando o conteudo ultrapassa a altura util.
        self._sidebar_scroll_host = ttk.Frame(self.sidebar)
        self._sidebar_scroll_host.pack(fill=BOTH, expand=True)

        self._sidebar_canvas = Canvas(
            self._sidebar_scroll_host,
            highlightthickness=0,
            borderwidth=0,
            background="#f4f7f6",
            width=1,
            height=1,
        )
        self._sidebar_scrollbar = ttk.Scrollbar(
            self._sidebar_scroll_host,
            orient="vertical",
            command=self._sidebar_canvas.yview,
        )
        self._sidebar_canvas.configure(yscrollcommand=self._sidebar_scrollbar.set)
        self._sidebar_canvas.pack(side=LEFT, fill=BOTH, expand=True)

        self._sidebar_inner = ttk.Frame(self._sidebar_canvas)
        self._sidebar_window = self._sidebar_canvas.create_window(
            (0, 0), window=self._sidebar_inner, anchor="nw",
        )
        self._sidebar_inner.bind("<Configure>", lambda _e: self._sync_sidebar_scroll())
        self._sidebar_canvas.bind("<Configure>", self._on_sidebar_canvas_configure)
        self._bind_mousewheel_recursive(self._sidebar_scroll_host)

        host = self._sidebar_inner

        # 1. Botao Selecionar video(s)
        self.select_button = ttk.Button(
            host,
            text="Selecionar vídeo",
            command=self.select_input,
            style="Ffmpeg.Sidebar.TButton",
        )
        self.select_button.pack(fill=X, pady=(0, 4))
        create_tooltip(
            self.select_button,
            "Selecione um vídeo (modo individual com player) ou vários vídeos (modo lote).",
        )

        # 2. Informacoes do video original / resumo do lote (sempre visiveis, sem expansor)
        self.info_frame = ttk.Frame(host)
        self.info_frame.pack(fill=X, pady=(0, 5))

        self.source_title_label = self.tk.Label(
            self.info_frame,
            textvariable=self.source_title_var,
            background="#f4f7f6",
            foreground="#10201f",
            font=("Segoe UI Semibold", 8),
            anchor="w",
            justify="left",
        )
        create_tooltip(self.source_title_label, self.source_title_var.get)

        self.source_info_label = self.tk.Label(
            self.info_frame,
            textvariable=self.source_info_var,
            background="#f4f7f6",
            foreground="#33403e",
            font=("Segoe UI", 8),
            anchor="w",
            justify="left",
        )
        self.source_info_label.pack(fill=X)

        # 3. Atalho de conversao
        presets_block = ttk.Frame(host)
        presets_block.pack(fill=X, pady=(0, 5))
        ttk.Label(presets_block, text="Atalho de conversão", style="Muted.TLabel").pack(anchor="w", pady=(0, 2))

        grid = ttk.Frame(presets_block)
        grid.pack(fill=X)
        grid.columnconfigure(0, weight=1, uniform="convert_presets")
        grid.columnconfigure(1, weight=1, uniform="convert_presets")

        self.preset_buttons: dict[vc.Preset, Any] = {}
        preset_grid = (
            (vc.Preset.CURRENT, 0, 0),
            (vc.Preset.BALANCED, 0, 1),
            (vc.Preset.SHARE, 1, 0),
            (vc.Preset.MAXIMUM, 1, 1),
        )
        for preset_item, row, col in preset_grid:
            btn = self.tk.Label(
                grid,
                text=vc.format_preset_label(preset_item),
                height=1,
                borderwidth=1,
                relief="solid",
                font=("Segoe UI", 8),
                cursor="hand2",
                pady=2,
            )
            btn.grid(
                row=row,
                column=col,
                sticky="ew",
                padx=(0, 3) if col == 0 else 0,
                pady=(0, 3) if row == 0 else 0,
            )
            btn.bind("<Button-1>", lambda _e, target=preset_item: self.apply_preset(target))
            create_tooltip(btn, vc.format_preset_description(preset_item))
            self.preset_buttons[preset_item] = btn

        self.custom_preset_button = self.tk.Label(
            presets_block,
            text="Personalizado (Custom)…",
            height=1,
            borderwidth=1,
            relief="solid",
            font=("Segoe UI", 8),
            cursor="hand2",
            pady=2,
        )
        self.custom_preset_button.pack(fill=X, pady=(2, 0))
        self.custom_preset_button.bind("<Button-1>", lambda _e: self.open_custom_dialog())
        create_tooltip(
            self.custom_preset_button,
            "Definir manualmente largura, altura, FPS e bitrate de vídeo.",
        )

        # 4. Campos principais (label e seletor na mesma linha, alinhados em grade)
        self.primary_fields_frame = ttk.Frame(host)
        self.primary_fields_frame.pack(fill=X, pady=(0, 4))
        self.primary_fields_frame.columnconfigure(0, minsize=_LABEL_COL_WIDTH)
        self.primary_fields_frame.columnconfigure(1, weight=1)

        self.resolution_label, self.resolution_combo = self._inline_combo_row(
            self.primary_fields_frame, 0, "Resolução", self.resolution_var,
        )
        self.resolution_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_resolution_selected())

        self.fps_label, self.fps_combo = self._inline_combo_row(
            self.primary_fields_frame, 1, "FPS", self.fps_var,
        )
        self.fps_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_fps_selected())

        # 5. Configuracoes avancadas (titulo centralizado, sempre visiveis)
        self.advanced_title_label = ttk.Label(
            host,
            text="Configurações avançadas",
            style="Muted.TLabel",
            anchor="center",
            justify="center",
        )
        self.advanced_title_label.pack(fill=X, pady=(0, 4))

        self.advanced_card = ttk.Frame(host)
        self.advanced_card.pack(fill=X, pady=(0, 4))
        self.advanced_card.columnconfigure(0, minsize=_LABEL_COL_WIDTH)
        self.advanced_card.columnconfigure(1, weight=1)

        self.bitrate_label, self.bitrate_combo = self._inline_combo_row(
            self.advanced_card, 0, "Bitrate", self.bitrate_var,
        )
        self.codec_label, self.codec_combo = self._inline_combo_row(
            self.advanced_card, 1, "Codec", self.codec_var,
        )
        self.audio_label, self.audio_combo = self._inline_combo_row(
            self.advanced_card, 2, "Áudio", self.audio_var,
        )
        self.speed_label, self.speed_combo = self._inline_combo_row(
            self.advanced_card, 3, "Velocidade", self.speed_var,
        )

        self.bitrate_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_bitrate_selected())
        self.codec_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_codec_selected())
        self.audio_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_audio_selected())
        self.speed_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_speed_selected())

        parallel_row = ttk.Frame(self.advanced_card)
        parallel_row.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        self.parallel_check = ttk.Checkbutton(
            parallel_row,
            text="Paralelismo",
            variable=self.parallel_var,
            command=self._on_parallel_changed,
        )
        self.parallel_check.pack(side=LEFT)
        self.parallel_help_button = create_info_marker(
            parallel_row,
            "Processamento paralelo",
            "No modo por trechos, corta o vídeo nos keyframes em partes equilibradas, converte em "
            "paralelo e junta no MP4 final mantendo o áudio contínuo. Em lotes de múltiplos vídeos, "
            "você também pode marcar 'Paralelismo por arquivos' para converter vários vídeos ao "
            "mesmo tempo sem custo de corte/junção. Em vídeo único na GPU, o modo sequencial costuma "
            "ser mais rápido; se ocorrer falha no modo por trechos, repete automaticamente no modo "
            "sequencial.",
        )
        self.parallel_help_button.pack(side=LEFT, padx=(3, 0))

        self.parallel_segments_frame = ttk.Frame(parallel_row)
        self.parallel_segments_label = ttk.Label(
            self.parallel_segments_frame,
            textvariable=self.parallel_count_label_var,
            style="Muted.TLabel",
        )
        self.parallel_segments_label.pack(side=LEFT, padx=(10, 2))
        self.parallel_segments_entry = ttk.Entry(
            self.parallel_segments_frame, textvariable=self.parallel_segments_var, width=5,
        )
        self.parallel_segments_entry.pack(side=LEFT, padx=(0, 3))
        self.parallel_segments_var.trace_add("write", lambda *_: self._on_parallel_segments_changed())
        create_tooltip(
            self.parallel_segments_entry,
            f"1–{vc.MAX_CONVERSION_PROCESSES} processos simultâneos. Em branco usa a contagem padrão do modo.",
        )

        self.parallel_by_files_row = ttk.Frame(self.advanced_card)
        self.parallel_by_files_row.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        self.parallel_by_files_check = ttk.Checkbutton(
            self.parallel_by_files_row,
            text="Paralelismo por arquivos",
            variable=self.parallel_by_files_var,
            command=self._on_parallel_by_files_changed,
        )
        self.parallel_by_files_check.pack(side=LEFT, padx=(14, 0))
        self.parallel_by_files_help_button = create_info_marker(
            self.parallel_by_files_row,
            "Paralelismo por arquivos",
            "Converte vários vídeos do lote simultaneamente em vez de dividir cada vídeo em trechos, "
            "eliminando a etapa de corte e junção. Respeita a quantidade informada ao lado (ou usa "
            "escolha automática conforme GPU/CPU). Recomendado para lotes.",
        )
        self.parallel_by_files_help_button.pack(side=LEFT, padx=(3, 0))
        self.parallel_by_files_row.grid_remove()

        strategy_row = ttk.Frame(self.advanced_card)
        strategy_row.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(3, 0))
        self.parallel_auto_check = ttk.Checkbutton(
            strategy_row,
            text="Automático",
            variable=self.parallel_auto_var,
            command=self._on_parallel_auto_changed,
        )
        self.parallel_auto_check.pack(side=LEFT)
        create_tooltip(
            self.parallel_auto_check,
            "Restaura a estratégia e a contagem recomendadas para a seleção atual. "
            "Alterar as opções de paralelismo desmarca o modo automático.",
        )
        self.threads_button = ttk.Button(
            strategy_row, text="Ajustar threads…", command=self.open_threads_dialog, style="Ffmpeg.Sidebar.TButton",
        )
        self.threads_button.pack(side=RIGHT)
        self.parallel_feedback_label = ttk.Label(
            self.advanced_card, textvariable=self.parallel_feedback_var, style="Muted.TLabel", wraplength=200,
        )
        self.parallel_feedback_label.grid(row=7, column=0, columnspan=2, sticky="ew")
        self.parallel_summary_label = ttk.Label(
            self.advanced_card, textvariable=self.parallel_summary_var, style="Muted.TLabel",
            wraplength=200, justify="left",
        )
        self.parallel_summary_label.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(3, 0))

        # 6. Estimativa compacta no painel esquerdo (Tamanho + Economia)
        self.estimate_title_label = ttk.Label(
            host,
            text="Estimativa",
            style="Muted.TLabel",
            anchor="center",
            justify="center",
        )
        self.estimate_title_label.pack(fill=X, pady=(0, 2))
        self.estimate_card = self.tk.Frame(
            host,
            background="#ffffff",
            highlightthickness=1,
            highlightbackground="#d7e1dc",
            padx=6,
            pady=4,
        )
        self.estimate_card.pack(fill=X, pady=(0, 4))
        self.estimate_label = self.tk.Label(
            self.estimate_card,
            textvariable=self.estimate_var,
            background="#ffffff",
            foreground="#243230",
            font=("Segoe UI", 8),
            anchor="w",
            justify="left",
        )
        self.estimate_label.pack(fill=X)

        # 7. Resultado real compacto, fixo no bottom da lateral esquerda
        # (fora da area rolavel: fica ancorado acima do rodape de pasta de saida,
        # mesmo quando ha espaco livre acima).
        self.result_pin = ttk.Frame(self.sidebar)
        self.result_pin.pack(side=BOTTOM, fill=X)
        self.result_card = self.tk.Frame(
            self.result_pin,
            background="#eef6f1",
            highlightthickness=1,
            highlightbackground="#9ccbb0",
            padx=6,
            pady=4,
        )
        self.tk.Label(
            self.result_card,
            textvariable=self.result_title_var,
            background="#eef6f1",
            foreground="#16833a",
            font=("Segoe UI Semibold", 8),
            anchor="w",
        ).pack(fill=X)
        self.result_stats_label = self.tk.Label(
            self.result_card,
            textvariable=self.result_stats_var,
            background="#eef6f1",
            foreground="#14532d",
            font=("Segoe UI", 8),
            anchor="w",
            justify="left",
        )
        self.result_stats_label.pack(fill=X, pady=(2, 3))
        res_actions = self.tk.Frame(self.result_card, background="#eef6f1")
        res_actions.pack(fill=X)
        res_actions.columnconfigure(0, weight=1, uniform="conv_res_btn")
        res_actions.columnconfigure(1, weight=1, uniform="conv_res_btn")
        self.open_output_file_button = ttk.Button(
            res_actions, text="Abrir vídeo", command=self.open_last_output_file, style="Ffmpeg.Sidebar.TButton",
        )
        self.open_output_file_button.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.open_output_folder_button = ttk.Button(
            res_actions, text="Abrir pasta", command=self.open_last_output_folder, style="Ffmpeg.Sidebar.TButton",
        )
        self.open_output_folder_button.grid(row=0, column=1, sticky="ew")

        self._bind_mousewheel_recursive(host)
        self._bind_mousewheel_recursive(self.result_pin)

    @staticmethod
    def _inline_combo_row(
        parent: ttk.Frame,
        row: int,
        label_text: str,
        var: StringVar,
    ) -> tuple[ttk.Label, ttk.Combobox]:
        lbl = ttk.Label(parent, text=label_text, style="Muted.TLabel", anchor="w")
        lbl.grid(row=row, column=0, sticky="w", padx=(0, 4), pady=(0, 3))
        combo = ttk.Combobox(parent, textvariable=var, state="disabled", width=14)
        combo.grid(row=row, column=1, sticky="ew", pady=(0, 3))
        create_tooltip(combo, var.get)
        return lbl, combo

    def _bind_mousewheel_recursive(self, widget) -> None:
        def on_wheel(event) -> None:
            if self._sidebar_scrollbar.winfo_manager():
                delta = -1 if event.delta > 0 else 1
                self._sidebar_canvas.yview_scroll(delta, "units")
        try:
            widget.bind("<MouseWheel>", on_wheel, add="+")
        except Exception:
            pass
        for child in widget.winfo_children():
            if not isinstance(child, ttk.Combobox):
                self._bind_mousewheel_recursive(child)

    def _on_sidebar_canvas_configure(self, event=None) -> None:
        width = int(getattr(event, "width", 0) or self._sidebar_canvas.winfo_width() or 0)
        if width > 10:
            self._sidebar_canvas.itemconfigure(self._sidebar_window, width=width)
            wrap = max(140, width - 8)
            card_wrap = max(126, width - 20)
            for lbl in (self.source_title_label, self.source_info_label):
                try:
                    lbl.configure(wraplength=wrap)
                except Exception:
                    pass
            for lbl in (self.estimate_label, self.result_stats_label, self.parallel_summary_label,
                        self.parallel_feedback_label):
                try:
                    lbl.configure(wraplength=card_wrap)
                except Exception:
                    pass
        self._sync_sidebar_scroll()

    def _sync_sidebar_scroll(self) -> None:
        try:
            canvas_h = self._sidebar_canvas.winfo_height()
            req_h = self._sidebar_inner.winfo_reqheight()
            req_w = max(1, self._sidebar_canvas.winfo_width())
            self._sidebar_canvas.configure(scrollregion=(0, 0, req_w, max(req_h, canvas_h)))
            needs_scroll = canvas_h > 20 and req_h > canvas_h + 2
            if needs_scroll:
                if not self._sidebar_scrollbar.winfo_manager():
                    self._sidebar_scrollbar.pack(side=RIGHT, fill=Y)
            else:
                if self._sidebar_scrollbar.winfo_manager():
                    self._sidebar_scrollbar.pack_forget()
                self._sidebar_canvas.yview_moveto(0.0)
        except Exception:
            pass

    def _build_workspace(self) -> None:
        from ffmpeg_tools_panel import RangeTimeline

        # --- Modo Individual / Vazio: Player identico ao da ferramenta Juntar Videos ---
        self.single_view = ttk.Frame(self.workspace)
        self.convert_preview = self.panel._create_preview_stage(self.single_view, "")
        self.convert_play_button = self.panel._add_preview_speed_controls(self.single_view)
        self.convert_timeline = RangeTimeline(self.single_view, self._on_timeline_changed, select_range=False)
        self.convert_timeline.pack(fill=X, pady=(0, 2))
        self.panel._add_preview_time_label(self.single_view, self.convert_current_var)

        # Expoe referencias no painel no mesmo padrao de join_preview / cut_preview
        self.panel.convert_preview = self.convert_preview
        self.panel.convert_play_button = self.convert_play_button
        self.panel.convert_timeline = self.convert_timeline
        self.panel.convert_current_var = self.convert_current_var

        # --- Modo Batch (2+ videos): Fila de conversao, preview de adaptacoes e progresso ---
        self.batch_view = ttk.Frame(self.workspace)

        batch_header = ttk.Frame(self.batch_view)
        batch_header.pack(fill=X, pady=(0, 6))
        ttk.Label(
            batch_header,
            textvariable=self.batch_header_var,
            font=("Segoe UI Semibold", 10),
        ).pack(side=LEFT, fill=X, expand=True)

        self.batch_add_button = ttk.Button(
            batch_header, text="+ Adicionar", command=self.add_videos, style="Ffmpeg.Sidebar.TButton",
        )
        self.batch_add_button.pack(side=RIGHT, padx=(4, 0))
        self.batch_remove_button = ttk.Button(
            batch_header, text="Remover", command=self.remove_selected_videos, style="Ffmpeg.Sidebar.TButton",
        )
        self.batch_remove_button.pack(side=RIGHT, padx=(4, 0))
        self.batch_clear_button = ttk.Button(
            batch_header, text="Limpar", command=self.clear_videos, style="Ffmpeg.Sidebar.TButton",
        )
        self.batch_clear_button.pack(side=RIGHT)

        tree_host = ttk.Frame(self.batch_view)
        tree_host.pack(fill=BOTH, expand=True, pady=(0, 6))
        tree_host.columnconfigure(0, weight=1)
        tree_host.rowconfigure(0, weight=1)

        self.batch_tree = ttk.Treeview(
            tree_host,
            columns=("file", "original", "target", "status"),
            show="headings",
            selectmode="extended",
        )
        self.batch_tree.heading("file", text="Arquivo", anchor="w")
        self.batch_tree.heading("original", text="Original", anchor="w")
        self.batch_tree.heading("target", text="Saída prevista", anchor="w")
        self.batch_tree.heading("status", text="Status", anchor="w")
        self.batch_tree.column("file", width=150, minwidth=95, stretch=True, anchor="w")
        self.batch_tree.column("original", width=130, minwidth=90, stretch=True, anchor="w")
        self.batch_tree.column("target", width=140, minwidth=95, stretch=True, anchor="w")
        self.batch_tree.column("status", width=120, minwidth=85, stretch=True, anchor="w")

        tree_y = ttk.Scrollbar(tree_host, orient="vertical", command=self.batch_tree.yview)
        tree_x = ttk.Scrollbar(tree_host, orient="horizontal", command=self.batch_tree.xview)
        self.batch_tree.configure(yscrollcommand=tree_y.set, xscrollcommand=tree_x.set)
        self.batch_tree.grid(row=0, column=0, sticky="nsew")
        tree_y.grid(row=0, column=1, sticky="ns")
        tree_x.grid(row=1, column=0, sticky="ew")

        self.batch_tree.tag_configure("pending", foreground="#33403e")
        self.batch_tree.tag_configure("adapted", foreground="#286c60")
        self.batch_tree.tag_configure("running", foreground="#9a6b00")
        self.batch_tree.tag_configure("done", foreground="#16833a")
        self.batch_tree.tag_configure("failed", foreground="#b3261e")
        self.batch_tree.tag_configure("cancelled", foreground="#667371")
        self.batch_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_batch_tree_select())
        self.batch_tree.bind("<Double-1>", lambda _e: self._open_selected_batch_output())
        self.batch_tree.bind("<Delete>", lambda _e: self.remove_selected_videos())

        # Rodape de detalhes do item selecionado + progresso geral
        self.batch_detail_label = ttk.Label(
            self.batch_view,
            textvariable=self.batch_detail_var,
            style="Muted.TLabel",
            anchor="w",
            justify="left",
        )
        self.batch_detail_label.pack(fill=X, pady=(0, 4))

        self.batch_progress_frame = ttk.Frame(self.batch_view)
        self.batch_progress_frame.pack(fill=X, pady=(0, 4))
        self.batch_progress_label = ttk.Label(
            self.batch_progress_frame,
            textvariable=self.batch_progress_text_var,
            style="Muted.TLabel",
            anchor="w",
        )
        self.batch_progress_label.pack(fill=X, pady=(0, 2))
        self.batch_progress_bar = ttk.Progressbar(
            self.batch_progress_frame,
            variable=self.batch_progress_var,
            maximum=100,
        )
        self.batch_progress_bar.pack(fill=X)

        self.workspace.bind("<Configure>", self._on_workspace_configure, add="+")
        self._set_workspace_mode("single")

    def _on_workspace_configure(self, event=None) -> None:
        width = int(getattr(event, "width", 0) or self.workspace.winfo_width() or 0)
        if width <= 40:
            return
        wrap = max(180, width - 24)
        for lbl in (self.batch_detail_label,):
            try:
                lbl.configure(wraplength=wrap)
            except Exception:
                pass

    def _set_workspace_mode(self, mode: str) -> None:
        if mode == self._active_view_mode:
            return
        self._active_view_mode = mode
        if mode == "batch":
            self._release_player()
            self.single_view.pack_forget()
            self.batch_view.pack(fill=BOTH, expand=True)
        else:
            self.batch_view.pack_forget()
            self.single_view.pack(fill=BOTH, expand=True)
            self.root.after_idle(lambda: self.panel._fit_preview_stage(self.convert_preview))

    def _release_player(self) -> None:
        """Para o player de Converter Videos e libera recursos do arquivo anterior."""
        ctx = self.panel.tool_preview_contexts.pop("convert", None)
        if self.panel.preview_context is ctx and ctx is not None:
            self.panel._stop_preview()
            self.panel.preview_context = None
        elif getattr(self.panel, "preview_context", None) and self.panel.preview_context.get("tool") == "convert":
            self.panel._stop_preview()
            self.panel.preview_context = None
        try:
            self.convert_timeline.set_media(0)
            self.convert_current_var.set(self.panel._clock(0))
            self.panel._reset_preview_view(self.convert_preview, 0, 0)
            self.panel._preview_show_hint(self.convert_preview, "")
            self.panel.preview_still_key.pop(self.convert_preview, None)
        except Exception:
            pass

    def _activate_single_player(self, path: Path, meta: vc.VideoMeta) -> None:
        """Carrega o video no player nativo (identico ao Juntar Videos)."""
        self._set_workspace_mode("single")
        profile = _media_profile_from_meta(meta)
        previous_context = self.panel.preview_context
        is_active_tab = self.panel.active_tool_var.get() == "Converter Vídeos"
        self.panel._activate_preview(
            path,
            self.convert_preview,
            self.convert_timeline,
            self.convert_current_var,
            self.convert_play_button,
            "convert",
            media=profile,
        )
        if not is_active_tab and previous_context is not None and previous_context.get("tool") != "convert":
            self.panel.preview_context = previous_context
        self.root.after_idle(lambda: self.panel._fit_preview_stage(self.convert_preview))

    def _on_timeline_changed(self, target: str, seconds: float) -> None:
        self.panel._timeline_changed(target, seconds, self.convert_current_var)

    # -----------------------------------------------------------------------
    # Encoders e estado derivado
    # -----------------------------------------------------------------------

    def current_caps(self) -> vc.EncoderCaps:
        options = tuple(getattr(self.panel, "available_encoder_options", ()) or ())
        aac = bool(getattr(self.panel, "aac_encoder_available", True))
        return vc.EncoderCaps(
            options=options,
            aac=aac,
            encoder_path=self.panel._encoder_path(),
            encoder_advanced=self.panel._advanced_key(),
        )

    def _requested_parallel_count(self) -> int | None:
        raw = self.parallel_segments_var.get().strip()
        if raw.isascii() and raw.isdecimal():
            try:
                count = int(raw)
            except ValueError:
                return None
            if 1 <= count <= vc.MAX_CONVERSION_PROCESSES:
                return count
        return None

    def parallel_count_error(self) -> str | None:
        """Retorna a mensagem que deve bloquear Executar quando o campo se aplica."""
        if self.parallel_var.get() and self.parallel_segments_var.get().strip() and self._requested_parallel_count() is None:
            try:
                eligible = self._parallel_eligible(self._parallel_candidates(), self.current_caps())
            except (RuntimeError, ValueError):
                eligible = False
            if eligible:
                return f"Processos: use um inteiro de 1–{vc.MAX_CONVERSION_PROCESSES} ou deixe em branco."
        return None

    def current_parallel_config(self) -> vc.ParallelConfig:
        enabled = bool(self.parallel_var.get())
        return vc.ParallelConfig(
            enabled=enabled,
            requested_segments=self._requested_parallel_count() if enabled else None,
            by_files=bool(enabled and self._can_parallelize_files() and self.parallel_by_files_var.get()),
            threads=self._thread_overrides,
        )

    @staticmethod
    def _parallel_eligible(candidates: list[tuple[vc.VideoMeta, vc.ConversionConfig]], caps: vc.EncoderCaps) -> bool:
        return len(candidates) >= 2 or any(vc.is_parallel_eligible(meta, caps, cfg) for meta, cfg in candidates)

    def _can_parallelize_files(self) -> bool:
        return self.is_batch_mode and len(self._valid_batch_items()) >= 2

    def _parallel_candidates(self) -> list[tuple[vc.VideoMeta, vc.ConversionConfig]]:
        if self.is_batch_mode:
            return [(item.meta, item.config) for item in self._batch_plan.items] if self._batch_plan else []
        if self.source_meta is not None and self.config is not None:
            return [(self.source_meta, self.config)]
        return []

    def _recommended_parallel(self, caps: vc.EncoderCaps, cpu_count: int) -> vc.ParallelConfig:
        if self._can_parallelize_files():
            return vc.ParallelConfig(enabled=True, by_files=True)
        for meta, cfg in self._parallel_candidates():
            if vc.recommended_single_parallel(meta, caps, cfg, cpu_count):
                return vc.ParallelConfig(enabled=True)
        return vc.ParallelConfig()

    def uses_video_encoder(self) -> bool:
        if self.is_batch_mode:
            if self._batch_plan is not None and self._batch_plan.items:
                return any(not item.is_copy for item in self._batch_plan.items)
            return True
        if self.source_meta is None or self.config is None:
            return True
        return not vc.copies_video(self.source_meta, self.config)

    def task_codec_and_seconds(self) -> tuple[str, float]:
        codec = self.config.codec.stream if self.config is not None else "h264"
        if self.is_batch_mode:
            metas = [m for _, m in self._valid_batch_items()]
            seconds = max(((m.duration_ms or 0) / 1000.0 for m in metas), default=0.0)
            return codec, seconds
        seconds = ((self.source_meta.duration_ms or 0) / 1000.0) if self.source_meta is not None else 0.0
        return codec, seconds

    def _task_encoder_items(self) -> list[tuple[vc.VideoMeta, vc.ConversionConfig]]:
        if self.is_batch_mode:
            if self._batch_plan is not None and self._batch_plan.items:
                return [(item.meta, item.config) for item in self._batch_plan.items]
            if self.config is None:
                return []
            caps = self.current_caps()
            pairs: list[tuple[vc.VideoMeta, vc.ConversionConfig]] = []
            for meta in (m for _, m in self._valid_batch_items()):
                cfg, _ = vc.adapt_config_for_video(meta, caps, self.config, preset=self.active_preset)
                pairs.append((meta, cfg))
            return pairs
        if self.source_meta is None or self.config is None:
            return []
        return [(self.source_meta, self.config)]

    def task_encoder_choices(self) -> list[vc.EncoderChoice]:
        """Escolha de encoder por item, com dimensoes e duracao de cada video."""
        caps = self.current_caps()
        choices: list[vc.EncoderChoice] = []
        for meta, cfg in self._task_encoder_items():
            if vc.copies_video(meta, cfg):
                continue
            size = vc.target_resolution(meta, cfg)
            choice = caps.resolve_choice(
                cfg.codec,
                duration_s=(meta.duration_ms or 0) / 1000.0,
                width=size.width,
                height=size.height,
            )
            if choice is not None:
                choices.append(choice)
        return choices

    def is_busy(self) -> bool:
        return bool(self.panel.running or self.probing)

    def on_tab_selected(self) -> None:
        self.render()
        if not self.is_batch_mode:
            self.root.after_idle(lambda: self.panel._fit_preview_stage(self.convert_preview))

    def on_encoder_settings_changed(self) -> None:
        caps = self.current_caps()
        if self.is_batch_mode:
            metas = [m for _, m in self._valid_batch_items()]
            if metas and self.config is not None and self.active_preset is not None:
                try:
                    self.config = vc.build_batch_preset(metas, caps, self.active_preset)
                except (ValueError, RuntimeError):
                    pass
        elif self.source_meta is not None and self.config is not None and self.active_preset is not None:
            try:
                self.config = vc.build_preset(self.source_meta, caps, self.active_preset)
            except (ValueError, RuntimeError):
                pass
        self.render()

    def on_output_dir_changed(self) -> None:
        pass

    def set_running(self, running: bool) -> None:
        self.render()

    # -----------------------------------------------------------------------
    # Selecao de entrada (1 ou varios videos) e sondagem assincrona
    # -----------------------------------------------------------------------

    def select_input(self) -> None:
        if self.is_busy():
            return
        chosen = filedialog.askopenfilenames(
            title="Selecionar vídeo(s) para converter",
            filetypes=VIDEO_DIALOG_FILETYPES,
        )
        if not chosen:
            return
        paths = [Path(item) for item in chosen]
        if len(paths) == 1:
            self.load_video(paths[0])
        else:
            self.load_videos(paths)

    def add_videos(self) -> None:
        if self.is_busy():
            return
        chosen = filedialog.askopenfilenames(
            title="Adicionar vídeos à fila",
            filetypes=VIDEO_DIALOG_FILETYPES,
        )
        if not chosen:
            return
        existing_keys = {str(p.resolve()).lower() for p in self.input_paths}
        merged = list(self.input_paths)
        for item in chosen:
            path = Path(item)
            key = str(path.resolve()).lower()
            if key not in existing_keys:
                existing_keys.add(key)
                merged.append(path)
        if len(merged) == len(self.input_paths):
            return
        self.load_videos(merged, preserve_known=True)

    def remove_selected_videos(self) -> None:
        if self.is_busy() or not self.is_batch_mode:
            return
        selected = set(self.batch_tree.selection())
        if not selected:
            return
        remaining = [
            p for p in self.input_paths
            if self._batch_row_by_key.get(str(p)) not in selected
        ]
        if len(remaining) == len(self.input_paths):
            return
        self._apply_remaining_paths(remaining)

    def clear_videos(self) -> None:
        if self.is_busy():
            return
        self._apply_remaining_paths([])

    def _apply_remaining_paths(self, remaining: list[Path]) -> None:
        self._invalidate_probes()
        self._cancel_keyframe_scan()
        self._clear_result()
        self._batch_outputs.clear()
        self._batch_errors.clear()
        keep_set = set(remaining)
        self.source_metas = {p: m for p, m in self.source_metas.items() if p in keep_set}
        self.probe_errors = {p: e for p, e in self.probe_errors.items() if p in keep_set}
        self.input_paths = list(remaining)
        self.panel.convert_inputs = list(remaining)

        if not remaining:
            self.input_path = None
            self.panel.convert_input = None
            self.source_meta = None
            self.config = None
            self.active_preset = vc.Preset.CURRENT
            self.input_var.set("Nenhum vídeo selecionado")
            self._set_workspace_mode("single")
            self._release_player()
            self.render()
            self.panel._refresh_encoder_control_state()
            self.panel._refresh_effective_encoder_label()
            return

        if len(remaining) == 1:
            only = remaining[0]
            self.input_path = only
            self.panel.convert_input = only
            self.input_var.set(only.name)
            known = self.source_metas.get(only)
            if known is not None:
                self.source_meta = known
                caps = self.current_caps()
                preset_to_use = self.active_preset or vc.Preset.CURRENT
                try:
                    self.config = vc.build_preset(known, caps, preset_to_use)
                    self.active_preset = preset_to_use
                except (ValueError, RuntimeError):
                    self.config = None
                self._activate_single_player(only, known)
                self.render()
                self.panel._refresh_encoder_control_state()
                self.panel._refresh_effective_encoder_label()
            else:
                self.load_video(only)
            return

        # Continua em modo batch (2+ videos)
        self.input_path = remaining[0]
        self.panel.convert_input = remaining[0]
        self.source_meta = None
        self.input_var.set(f"{len(remaining)} vídeos selecionados")
        metas = [m for _, m in self._valid_batch_items()]
        if metas:
            caps = self.current_caps()
            preset_to_use = self.active_preset or vc.Preset.CURRENT
            try:
                self.config = vc.build_batch_preset(metas, caps, preset_to_use)
                self.active_preset = preset_to_use
                self._config_error = None
            except (ValueError, RuntimeError) as exc:
                self.config = None
                self._config_error = str(exc)
        self._set_workspace_mode("batch")
        self.render()
        self.panel._refresh_encoder_control_state()
        self.panel._refresh_effective_encoder_label()

    def load_video(self, path: Path) -> None:
        if self.panel.running:
            return
        self._invalidate_probes()
        generation = self._probe_generation
        self._cancel_keyframe_scan()
        self._cached_keyframes_ms = None
        self._keyframes_scanned = False
        self._clear_result()
        self._release_player()
        self._set_workspace_mode("single")
        self.input_paths = [path]
        self.panel.convert_inputs = [path]
        self.source_metas = {}
        self.probe_errors = {}
        self.input_path = path
        self.panel.convert_input = path
        self.source_meta = None
        self.config = None
        self.input_var.set(path.name)
        self.probing = True
        self.source_title_var.set(path.name)
        self.source_info_var.set("Lendo informações do vídeo…")
        self.render()

        def worker() -> None:
            try:
                meta = self.probe_video_metadata(path)
            except Exception as exc:
                self._post_ui(lambda err=exc: self._on_probe_error(generation, path, err))
                return
            self._post_ui(lambda m=meta: self._on_probe_success(generation, path, m))

        threading.Thread(target=worker, name="sig-convert-probe", daemon=True).start()

    def load_videos(self, paths: list[Path], *, preserve_known: bool = False) -> None:
        if self.panel.running:
            return
        unique_paths: list[Path] = []
        seen: set[str] = set()
        for p in paths:
            key = str(p).lower()
            if key not in seen:
                seen.add(key)
                unique_paths.append(p)
        if not unique_paths:
            self.clear_videos()
            return
        if len(unique_paths) == 1:
            self.load_video(unique_paths[0])
            return

        self._invalidate_probes()
        generation = self._probe_generation
        self._cancel_keyframe_scan()
        self._cached_keyframes_ms = None
        self._keyframes_scanned = False
        self._clear_result()
        self._batch_outputs.clear()
        self._batch_errors.clear()
        self._set_workspace_mode("batch")

        old_metas = dict(self.source_metas) if preserve_known else {}
        old_errors = dict(self.probe_errors) if preserve_known else {}
        self.input_paths = unique_paths
        self.panel.convert_inputs = list(unique_paths)
        self.input_path = unique_paths[0]
        self.panel.convert_input = unique_paths[0]
        self.source_meta = None
        self.source_metas = {p: old_metas[p] for p in unique_paths if p in old_metas}
        self.probe_errors = {p: old_errors[p] for p in unique_paths if p in old_errors}
        self.input_var.set(f"{len(unique_paths)} vídeos selecionados")
        to_probe = [p for p in unique_paths if p not in self.source_metas]
        if not to_probe:
            self._finalize_batch_probe(generation)
            return

        self.probing = True
        self.source_info_var.set(f"Lendo {len(unique_paths)} vídeos…")
        self.batch_progress_var.set(0)
        self.batch_progress_text_var.set(f"Lendo metadados (0/{len(to_probe)})…")
        self.render()

        def worker() -> None:
            probed_metas: dict[Path, vc.VideoMeta] = {}
            probed_errs: dict[Path, str] = {}
            total = len(to_probe)
            max_workers = min(4, max(1, total))

            def probe_one(target: Path) -> tuple[Path, vc.VideoMeta | None, str | None]:
                try:
                    return target, self.probe_video_metadata(target), None
                except Exception as exc:
                    return target, None, str(exc)

            done_count = 0
            pool = None
            futures: list[concurrent.futures.Future] = []
            try:
                pool = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
                with self._probe_lock:
                    if generation != self._probe_generation:
                        pool.shutdown(wait=False, cancel_futures=True)
                        return
                    self._batch_probe_pool = pool
                futures = [pool.submit(probe_one, p) for p in to_probe]
                with self._probe_lock:
                    if generation == self._probe_generation:
                        self._batch_probe_futures = futures
                pending = set(futures)
                while pending:
                    if generation != self._probe_generation:
                        return
                    done, pending = concurrent.futures.wait(
                        pending, timeout=0.2, return_when=concurrent.futures.FIRST_COMPLETED
                    )
                    if generation != self._probe_generation:
                        return
                    for fut in done:
                        target, meta, err = fut.result()
                        done_count += 1
                        if meta is not None:
                            probed_metas[target] = meta
                        else:
                            probed_errs[target] = err or "Erro desconhecido"
                        pct = int(done_count * 100 / max(1, total))
                        self._post_ui_progress(
                            lambda d=done_count, t=total, p=pct: self._update_batch_probe_progress(generation, d, t, p),
                            ("batch-probe-progress", generation),
                        )
            except Exception as exc:
                if generation != self._probe_generation:
                    return
                for target in to_probe:
                    if target not in probed_metas and target not in probed_errs:
                        probed_errs[target] = str(exc) or "Erro inesperado ao ler metadados"
            finally:
                if pool is not None:
                    stale = generation != self._probe_generation
                    for future in futures:
                        future.cancel()
                    try:
                        pool.shutdown(wait=not stale, cancel_futures=stale)
                    except Exception:
                        pass
                with self._probe_lock:
                    if self._batch_probe_pool is pool:
                        self._batch_probe_pool = None
                    if self._batch_probe_futures is futures:
                        self._batch_probe_futures = []
            if generation != self._probe_generation:
                return
            self._post_ui(lambda: self._on_batch_probe_done(generation, probed_metas, probed_errs))

        threading.Thread(target=worker, name="sig-convert-batch-probe", daemon=True).start()

    def _update_batch_probe_progress(self, generation: int, done: int, total: int, pct: int) -> None:
        if generation != self._probe_generation:
            return
        self.batch_progress_var.set(pct)
        self.batch_progress_text_var.set(f"Lendo metadados ({done}/{total})…")

    def _on_batch_probe_done(
        self,
        generation: int,
        probed_metas: dict[Path, vc.VideoMeta],
        probed_errs: dict[Path, str],
    ) -> None:
        if generation != self._probe_generation:
            return
        self.source_metas.update(probed_metas)
        self.probe_errors.update(probed_errs)
        for path, err in probed_errs.items():
            self.panel._append_log(f"Converter Vídeos — erro ao ler '{path.name}': {err}")
        self._finalize_batch_probe(generation)

    def _finalize_batch_probe(self, generation: int) -> None:
        if generation != self._probe_generation:
            return
        self.probing = False
        self.batch_progress_var.set(0)
        self.batch_progress_text_var.set("")
        metas = [m for _, m in self._valid_batch_items()]
        caps = self.current_caps()
        if metas:
            preset_to_use = self.active_preset or vc.Preset.CURRENT
            try:
                self.config = vc.build_batch_preset(metas, caps, preset_to_use)
                self.active_preset = preset_to_use
                self._config_error = None
            except (ValueError, RuntimeError) as exc:
                self.config = None
                self._config_error = str(exc)
        else:
            self.config = None
            self._config_error = None
        self.render()
        self.panel._refresh_encoder_control_state()
        self.panel._refresh_effective_encoder_label()

    _stop_process = staticmethod(stop_process)

    def _register_probe_process(self, process: subprocess.Popen) -> None:
        with self._probe_lock:
            self._probe_processes.add(process)

    def _unregister_probe_process(self, process: subprocess.Popen) -> None:
        with self._probe_lock:
            self._probe_processes.discard(process)

    def _invalidate_probes(self) -> None:
        """Invalida a geração e cancela sondas/pendências sem esperar na UI."""
        self._probe_generation += 1
        with self._probe_lock:
            processes = list(self._probe_processes)
        for process in processes:
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
        with self._probe_lock:
            futures = list(self._batch_probe_futures)
            pool = self._batch_probe_pool
            self._batch_probe_futures = []
            self._batch_probe_pool = None
        for future in futures:
            future.cancel()
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    def _run_probe_process(
        self, cmd: list[str], *, timeout: float = MEDIA_PROBE_TIMEOUT_SECONDS, cancel_check=None,
    ) -> tuple[int, str, str]:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
        self._register_probe_process(process)
        deadline = time.monotonic() + timeout
        try:
            while True:
                if cancel_check is not None and cancel_check():
                    self._stop_process(process)
                    raise Cancelled()
                if time.monotonic() >= deadline:
                    self._stop_process(process)
                    raise RuntimeError("Tempo excedido ao ler as informações do vídeo.")
                try:
                    stdout, stderr = process.communicate(timeout=0.2)
                except subprocess.TimeoutExpired:
                    continue
                if cancel_check is not None and cancel_check():
                    raise Cancelled()
                return process.returncode, stdout or "", stderr or ""
        finally:
            self._unregister_probe_process(process)
            for stream in (process.stdout, process.stderr):
                if stream:
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass

    def probe_video_metadata(self, path: Path) -> vc.VideoMeta:
        """Sonda metadados completos com ffprobe (JSON) ou fallback via ffmpeg -i."""
        if not path.is_file():
            raise RuntimeError(f"Arquivo não encontrado: {path.name}")
        file_size = path.stat().st_size
        generation = self._probe_generation
        panel_running = bool(getattr(self.panel, "running", False))
        cancel_event = getattr(self.panel, "cancel_event", None)

        def cancel_check() -> bool:
            if generation != self._probe_generation:
                return True
            return bool(panel_running and cancel_event is not None and cancel_event.is_set())

        ffprobe = self.panel._get_ffprobe()
        if ffprobe is not None:
            cmd = [
                str(ffprobe),
                "-v", "error",
                "-of", "json",
                "-show_entries", FFPROBE_METADATA_ENTRIES,
                "-i", str(path),
            ]
            returncode, stdout, stderr = self._run_probe_process(cmd, cancel_check=cancel_check)
            if returncode == 0 and stdout.strip():
                data = json.loads(stdout)
                return vc.parse_ffprobe_metadata(data, fallback_size_bytes=file_size)
            detail = (stderr or stdout or "").strip().splitlines()
            tail = detail[-1][:200] if detail else f"código {returncode}"
            raise RuntimeError(f"Não foi possível ler as informações do vídeo: {tail}")

        media = self.panel._probe_media(path, cancel_check=cancel_check)
        if cancel_check():
            raise Cancelled()
        return vc.meta_from_media_profile(media, size_bytes=file_size, format_name=path.suffix.lstrip("."))

    def _on_probe_success(self, generation: int, path: Path, meta: vc.VideoMeta) -> None:
        if generation != self._probe_generation:
            return
        self.probing = False
        caps = self.current_caps()
        try:
            initial = vc.build_preset(meta, caps, vc.Preset.CURRENT)
        except (ValueError, RuntimeError) as exc:
            self.source_meta = None
            self.config = None
            self.source_info_var.set(f"Erro: {exc}")
            self.render()
            return
        self.input_paths = [path]
        self.panel.convert_inputs = [path]
        self.source_metas = {path: meta}
        self.probe_errors = {}
        self.input_path = path
        self.panel.convert_input = path
        self.source_meta = meta
        self.config = initial
        self.active_preset = vc.Preset.CURRENT
        self._clear_result()
        self._activate_single_player(path, meta)
        self.render()
        self.panel._refresh_encoder_control_state()
        self.panel._refresh_effective_encoder_label()
        if self.parallel_var.get():
            self._start_preview_keyframe_scan(path, meta)

    def _on_probe_error(self, generation: int, path: Path, error: Exception) -> None:
        if generation != self._probe_generation:
            return
        self.probing = False
        self.source_meta = None
        self.config = None
        self.source_title_var.set(path.name)
        self.source_info_var.set(f"Erro ao ler vídeo: {error}")
        self.render()
        self.panel._append_log(f"Converter Vídeos — erro ao ler '{path.name}': {error}")

    # -----------------------------------------------------------------------
    # Varredura de keyframes em background (para execucao paralela)
    # -----------------------------------------------------------------------

    def _cancel_keyframe_scan(self) -> None:
        self._keyframe_generation += 1
        with self._keyframe_lock:
            proc = self._keyframe_process
            self._keyframe_process = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    def _start_preview_keyframe_scan(self, path: Path, meta: vc.VideoMeta) -> None:
        if self.is_batch_mode:
            return
        if (meta.duration_ms or 0) < vc.MIN_PARALLEL_DURATION_MS:
            return
        if self._keyframes_scanned and self._cached_keyframes_ms is not None:
            return
        if not self.panel.running:
            cancel_event = getattr(self.panel, "cancel_event", None)
            if cancel_event is not None:
                cancel_event.clear()
        self._cancel_keyframe_scan()
        generation = self._keyframe_generation

        def worker() -> None:
            keyframes, scanned = self._extract_keyframes_ms(
                path, meta.video_index, cancel_check=lambda: generation != self._keyframe_generation,
            )
            self._post_ui(lambda: self._on_keyframes_ready(generation, path, keyframes, scanned))

        threading.Thread(target=worker, name="sig-convert-keyframes", daemon=True).start()

    def _on_keyframes_ready(self, generation: int, path: Path, keyframes: list[int], scanned: bool) -> None:
        if generation != self._keyframe_generation or self.input_path != path or self.panel.running:
            return
        self._cached_keyframes_ms = keyframes
        self._keyframes_scanned = scanned

    def _extract_keyframes_ms(
        self,
        path: Path,
        video_index: int,
        *,
        cancel_check,
    ) -> tuple[list[int], bool]:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        ffprobe = self.panel._get_ffprobe()
        if ffprobe is not None:
            cmd = [
                str(ffprobe),
                "-v", "error",
                "-select_streams", str(video_index),
                "-show_entries", "packet=pts_time,dts_time,flags",
                "-of", "csv=p=0",
                str(path),
            ]
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
            )
            with self._keyframe_lock:
                self._keyframe_process = proc
            deadline = time.monotonic() + KEYFRAME_SCAN_TIMEOUT_SECONDS
            try:
                while True:
                    if cancel_check():
                        self._stop_process(proc)
                        return [], False
                    if time.monotonic() >= deadline:
                        self._stop_process(proc)
                        return [], False
                    try:
                        output_text, _ = proc.communicate(timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        continue
                if cancel_check():
                    return [], False
                if proc.returncode == 0 and output_text:
                    keyframes: list[int] = []
                    for line in output_text.splitlines():
                        parts = [p.strip() for p in line.strip().split(",")]
                        if len(parts) < 2:
                            continue
                        pkt_flags = parts[-1]
                        if "K" not in pkt_flags:
                            continue
                        raw_ts = parts[0] if parts[0] and parts[0] != "N/A" else (parts[1] if len(parts) >= 3 else "")
                        try:
                            sec = float(raw_ts)
                        except ValueError:
                            continue
                        if sec >= 0.0:
                            keyframes.append(int(round(sec * 1000.0)))
                    if keyframes:
                        return sorted(set(keyframes)), True
            except Exception:
                if proc.poll() is None:
                    self._stop_process(proc)
                return [], False
            finally:
                if proc.poll() is None:
                    self._stop_process(proc)
                with self._keyframe_lock:
                    if self._keyframe_process is proc:
                        self._keyframe_process = None
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()

        try:
            seconds_list = self.panel._extract_keyframes(path, cancel_check=cancel_check)
            kfs = sorted({int(round(s * 1000.0)) for s in seconds_list if s >= 0.0})
            return kfs, bool(kfs)
        except Exception:
            return [], False

    # -----------------------------------------------------------------------
    # Interacoes da UI (presets, combos, avancadas, Custom, bitrate manual)
    # -----------------------------------------------------------------------

    def apply_preset(self, preset: vc.Preset) -> None:
        if self.is_busy():
            return
        caps = self.current_caps()
        if self.is_batch_mode:
            metas = [m for _, m in self._valid_batch_items()]
            if not metas:
                return
            try:
                self.config = vc.build_batch_preset(metas, caps, preset)
            except (ValueError, RuntimeError) as exc:
                messagebox.showerror("Converter Vídeos", str(exc))
                return
            self.active_preset = preset
            self._after_config_changed()
            return
        if self.source_meta is None:
            return
        try:
            self.config = vc.build_preset(self.source_meta, caps, preset)
        except (ValueError, RuntimeError) as exc:
            messagebox.showerror("Converter Vídeos", str(exc))
            return
        self.active_preset = preset
        self._after_config_changed()

    def _set_custom_config(self, cfg: vc.ConversionConfig) -> None:
        self.config = cfg
        self.active_preset = None
        self._after_config_changed()

    def _after_config_changed(self) -> None:
        self._clear_result()
        self.render()
        self.panel._refresh_encoder_control_state()
        self.panel._refresh_effective_encoder_label()
        if not self.is_batch_mode and self.parallel_var.get() and self.input_path is not None and self.source_meta is not None:
            self._start_preview_keyframe_scan(self.input_path, self.source_meta)

    def _on_resolution_selected(self) -> None:
        if self._syncing_combos or self.is_busy() or self.config is None:
            return
        idx = self.resolution_combo.current()
        if self.is_batch_mode:
            if 0 <= idx < len(self._batch_resolution_choices):
                chosen_edge = self._batch_resolution_choices[idx]
                self._set_custom_config(
                    replace(self.config, short_edge=chosen_edge, custom_width=None, custom_height=None)
                )
            return
        if self.source_meta is None:
            return
        if 0 <= idx < len(self._resolution_choices):
            chosen = self._resolution_choices[idx]
            self._set_custom_config(
                replace(self.config, short_edge=chosen.short_edge, custom_width=None, custom_height=None)
            )

    def _on_fps_selected(self) -> None:
        if self._syncing_combos or self.is_busy() or self.config is None:
            return
        if not self.is_batch_mode and self.source_meta is None:
            return
        idx = self.fps_combo.current()
        if 0 <= idx < len(self._fps_choices):
            chosen_fps = self._fps_choices[idx]
            self._set_custom_config(replace(self.config, fps=chosen_fps))

    def _on_bitrate_selected(self) -> None:
        if self._syncing_combos or self.is_busy() or self.config is None:
            return
        if not self.is_batch_mode and self.source_meta is None:
            return
        selected_text = self.bitrate_var.get()
        if selected_text == _CUSTOM_BITRATE_OPTION:
            self.open_manual_bitrate_dialog()
            return
        idx = self.bitrate_combo.current()
        if 0 <= idx < len(self._bitrate_choices):
            chosen_bps = self._bitrate_choices[idx]
            self._set_custom_config(replace(self.config, video_bps=chosen_bps))

    def _codec_available_for_current(self, codec: vc.Codec) -> bool:
        caps = self.current_caps()
        if self.config is None:
            return False
        if self.is_batch_mode:
            metas = [m for _, m in self._valid_batch_items()]
            if not metas:
                return False
            shared = replace(self.config, codec=codec)
            for meta in metas:
                try:
                    cfg, _ = vc.adapt_config_for_video(meta, caps, shared, preset=self.active_preset)
                except (ValueError, RuntimeError):
                    return False
                if cfg.codec != codec:
                    return False
                if vc.copies_video(meta, cfg):
                    continue
                size = vc.target_resolution(meta, cfg)
                try:
                    choice = caps.resolve_choice(
                        codec,
                        duration_s=(meta.duration_ms or 0) / 1000.0,
                        width=size.width,
                        height=size.height,
                    )
                except (ValueError, RuntimeError):
                    return False
                if choice is None:
                    return False
            return True
        if self.source_meta is None:
            return False
        candidate = replace(self.config, codec=codec)
        if vc.copies_video(self.source_meta, candidate):
            return True
        try:
            size = vc.target_resolution(self.source_meta, candidate)
            choice = caps.resolve_choice(
                codec,
                duration_s=(self.source_meta.duration_ms or 0) / 1000.0,
                width=size.width,
                height=size.height,
            )
        except (ValueError, RuntimeError):
            return False
        return choice is not None

    def _on_codec_selected(self) -> None:
        if self._syncing_combos or self.is_busy() or self.config is None:
            return
        idx = self.codec_combo.current()
        if not (0 <= idx < len(self._codec_choices)):
            return
        next_codec = self._codec_choices[idx]
        if not self._codec_available_for_current(next_codec):
            self._set_custom_config(
                replace(
                    self.config,
                    codec=next_codec,
                    short_edge=None,
                    custom_width=None,
                    custom_height=None,
                    fps=None,
                    video_bps=None,
                    custom_values=False,
                    auto_profile=vc.AutoProfile.ORIGINAL,
                )
            )
        else:
            self._set_custom_config(replace(self.config, codec=next_codec))

    def _on_audio_selected(self) -> None:
        if self._syncing_combos or self.is_busy() or self.config is None:
            return
        if not self.is_batch_mode and self.source_meta is None:
            return
        idx = self.audio_combo.current()
        if 0 <= idx < len(self._audio_choices):
            self._set_custom_config(replace(self.config, audio=self._audio_choices[idx]))

    def _on_speed_selected(self) -> None:
        if self._syncing_combos or self.is_busy() or self.config is None:
            return
        if not self.is_batch_mode and self.source_meta is None:
            return
        idx = self.speed_combo.current()
        if 0 <= idx < len(self._speed_choices):
            self._set_custom_config(replace(self.config, speed=self._speed_choices[idx]))

    def _on_parallel_changed(self) -> None:
        self.parallel_auto_var.set(False)
        self._update_parallel_controls()
        if not self.is_batch_mode and self.parallel_var.get() and self.input_path is not None and self.source_meta is not None:
            self._start_preview_keyframe_scan(self.input_path, self.source_meta)
        self.root.after_idle(self._sync_sidebar_scroll)

    def _on_parallel_by_files_changed(self) -> None:
        self.parallel_auto_var.set(False)
        self._update_parallel_controls()
        self.root.after_idle(self._sync_sidebar_scroll)

    def _on_parallel_segments_changed(self) -> None:
        if not self._resetting_parallel_count:
            self.parallel_auto_var.set(False)
            self._update_parallel_controls()

    def _on_parallel_auto_changed(self) -> None:
        if self.parallel_auto_var.get():
            self._resetting_parallel_count = True
            try:
                self.parallel_segments_var.set("")
            finally:
                self._resetting_parallel_count = False
        self._update_parallel_controls(choose_automatically=True)
        self.root.after_idle(self._sync_sidebar_scroll)

    def open_threads_dialog(self) -> None:
        if self.is_busy():
            return
        caps = self.current_caps()
        parallel = self.current_parallel_config()
        cores = physical_cpu_count()
        logical = os.cpu_count() or cores
        strategy, profiles = self._parallel_profile(caps, replace(parallel, threads=vc.ThreadOverrides()), cores, logical)
        if not profiles:
            return

        dlg = Toplevel(self.root)
        dlg.withdraw()
        dlg.title("Ajustar threads")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        body = ttk.Frame(dlg, padding=12)
        body.pack(fill=BOTH, expand=True)
        body.columnconfigure(1, weight=1)
        intro = (
            f"Por processo · {strategy}\n"
            "Vazio = padrão SIG; 0 = automático do FFmpeg.\n"
            f"Valores manuais: 1–{vc.MAX_CONVERSION_THREADS}. A saída GPU ignora esse campo.\n"
            "x265 usa até 15 threads de saída."
        )
        ttk.Label(body, text=intro, justify="left", wraplength=320).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 6),
        )
        default_text = "Padrão SIG para este modo:\n" + "\n".join(
            self._format_thread_profile(encoder, settings) for encoder, settings in profiles
        )
        ttk.Label(body, text=default_text, style="Muted.TLabel", justify="left", wraplength=320).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(0, 6),
        )
        fields = (
            ("decoder", "Entrada (-threads)"),
            ("encoder", "Saída (-threads:v)"),
            ("filters", "Filtros (-filter_threads)"),
        )
        entries = {}
        for row, (key, label) in enumerate(fields, start=2):
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", pady=2)
            entry = ttk.Entry(body, width=7)
            value = getattr(self._thread_overrides, key)
            if value is not None:
                entry.insert(0, str(value))
            entry.grid(row=row, column=1, sticky="e", padx=(12, 0), pady=2)
            entries[key] = entry
        error_var = StringVar(master=dlg)
        ttk.Label(body, textvariable=error_var, foreground="#b3261e", wraplength=320, justify="left").grid(
            row=5, column=0, columnspan=2, sticky="ew",
        )

        def restore() -> None:
            for entry in entries.values():
                entry.delete(0, "end")
                entry.state(["!invalid"])
            error_var.set("")

        def save() -> None:
            values = {}
            first_error = None
            has_x265 = any(encoder == "libx265" for encoder, _ in profiles)
            for key, label in fields:
                entry = entries[key]
                entry.state(["!invalid"])
                raw = entry.get().strip()
                try:
                    value = int(raw) if raw.isascii() and raw.isdecimal() else None
                except ValueError:
                    value = None
                limit = 15 if key == "encoder" and has_x265 else vc.MAX_CONVERSION_THREADS
                if raw and (value is None or not 0 <= value <= limit):
                    entry.state(["invalid"])
                    if first_error is None:
                        first_error = entry, f"{label}: use um inteiro de 0–{limit} ou deixe em branco."
                values[key] = value
            if first_error:
                entry, error = first_error
                error_var.set(error)
                entry.focus_set()
                return
            self._thread_overrides = vc.ThreadOverrides(**values)
            dlg.destroy()
            self._update_parallel_controls()

        actions = ttk.Frame(body)
        actions.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Button(actions, text="Restaurar padrões", command=restore).pack(side=LEFT)
        ttk.Button(actions, text="Salvar", command=save).pack(side=RIGHT)
        ttk.Button(actions, text="Cancelar", command=dlg.destroy).pack(side=RIGHT, padx=4)
        dlg.bind("<Return>", lambda _e: save())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.deiconify()
        dlg.grab_set()
        entries["decoder"].focus_set()

    def open_custom_dialog(self) -> None:
        if self.is_busy() or self.config is None:
            return
        cfg = self.config
        caps = self.current_caps()
        batch = self.is_batch_mode
        if batch:
            metas = [m for _, m in self._valid_batch_items()]
            if not metas:
                return
            for meta in metas:
                try:
                    cfg_item, _ = vc.adapt_config_for_video(meta, caps, cfg, preset=self.active_preset)
                except (ValueError, RuntimeError) as exc:
                    messagebox.showinfo("Converter Vídeos", str(exc))
                    return
                if vc.copies_video(meta, cfg_item):
                    continue
                size = vc.target_resolution(meta, cfg_item)
                try:
                    choice = caps.resolve_choice(
                        cfg_item.codec,
                        duration_s=(meta.duration_ms or 0) / 1000.0,
                        width=size.width,
                        height=size.height,
                    )
                except (ValueError, RuntimeError) as exc:
                    messagebox.showinfo("Converter Vídeos", str(exc))
                    return
                if choice is None:
                    messagebox.showinfo("Converter Vídeos", "Recodificação indisponível para o codec selecionado.")
                    return
            original = None
            selected = None
        else:
            if self.source_meta is None:
                return
            meta = self.source_meta
            if not vc.copies_video(meta, cfg):
                try:
                    size = vc.target_resolution(meta, cfg)
                    choice = caps.resolve_choice(
                        cfg.codec,
                        duration_s=(meta.duration_ms or 0) / 1000.0,
                        width=size.width,
                        height=size.height,
                    )
                except (ValueError, RuntimeError) as exc:
                    messagebox.showinfo("Converter Vídeos", str(exc))
                    return
                if choice is None:
                    messagebox.showinfo("Converter Vídeos", "Recodificação indisponível para o codec selecionado.")
                    return
            original = vc.resolutions(meta)[0]
            selected = vc.target_resolution(meta, cfg)

        dlg = Toplevel(self.root)
        dlg.title("Configuração personalizada")
        dlg.configure(background="#f4f7f6")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        body = ttk.Frame(dlg, padding=14)
        body.pack(fill=BOTH, expand=True)

        intro = (
            "Em lote, resolução e FPS funcionam como limite máximo: cada vídeo preserva "
            "proporção, orientação e nunca é ampliado."
            if batch
            else "Informe os valores desejados. Deixe em branco para manter o original ou automático."
        )
        ttk.Label(body, text=intro, style="Muted.TLabel", wraplength=360).pack(anchor="w", pady=(0, 10))

        res_caption = (
            "Resolução máxima (largura × altura em px)"
            if batch
            else f"Resolução (largura × altura em px — original: {original.width} × {original.height})"
        )
        ttk.Label(body, text=res_caption).pack(anchor="w")
        res_frame = ttk.Frame(body)
        res_frame.pack(fill=X, pady=(3, 2))
        if cfg.custom_width is not None:
            w_init = str(cfg.custom_width)
        elif not batch and selected is not None and cfg.short_edge is not None:
            w_init = str(selected.width)
        else:
            w_init = ""
        if cfg.custom_height is not None:
            h_init = str(cfg.custom_height)
        elif not batch and selected is not None and cfg.short_edge is not None:
            h_init = str(selected.height)
        else:
            h_init = ""
        w_var = StringVar(master=dlg, value=w_init)
        h_var = StringVar(master=dlg, value=h_init)
        w_entry = ttk.Entry(res_frame, textvariable=w_var, width=12)
        w_entry.pack(side=LEFT, fill=X, expand=True)
        ttk.Label(res_frame, text=" × ").pack(side=LEFT)
        h_entry = ttk.Entry(res_frame, textvariable=h_var, width=12)
        h_entry.pack(side=LEFT, fill=X, expand=True)
        res_err_var = StringVar(master=dlg, value="")
        ttk.Label(body, textvariable=res_err_var, foreground="#b3261e", font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 6))

        if batch:
            fps_caption = "FPS máximo (deixe vazio para manter o original de cada vídeo)"
        else:
            orig_fps_hint = f"{vc.format_decimal(self.source_meta.fps)} FPS" if self.source_meta.fps else "original"
            fps_caption = f"FPS (atual: {orig_fps_hint})"
        ttk.Label(body, text=fps_caption).pack(anchor="w")
        fps_var = StringVar(master=dlg, value=str(cfg.fps) if cfg.fps is not None else "")
        fps_entry = ttk.Entry(body, textvariable=fps_var)
        fps_entry.pack(fill=X, pady=(3, 2))
        fps_err_var = StringVar(master=dlg, value="")
        ttk.Label(body, textvariable=fps_err_var, foreground="#b3261e", font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 6))

        if batch:
            rate_hint = "automático por vídeo"
        else:
            eff_bps = vc.effective_video_bps(self.source_meta, cfg)
            rate_hint = f"automático: ~{max(1, eff_bps // 1000)} kbps" if eff_bps else "automático"
        ttk.Label(body, text=f"Bitrate em kbps ({rate_hint})").pack(anchor="w")
        rate_init = str(max(1, cfg.video_bps // 1000)) if cfg.video_bps is not None else ""
        rate_var = StringVar(master=dlg, value=rate_init)
        rate_entry = ttk.Entry(body, textvariable=rate_var)
        rate_entry.pack(fill=X, pady=(3, 2))
        rate_err_var = StringVar(master=dlg, value="")
        ttk.Label(body, textvariable=rate_err_var, foreground="#b3261e", font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 10))

        def apply() -> None:
            parsed = vc.parse_custom_inputs(w_var.get(), h_var.get(), fps_var.get(), rate_var.get())
            res_msgs = [m for m in (parsed.width_error, parsed.height_error) if m]
            res_err_var.set(" ".join(res_msgs))
            fps_err_var.set(parsed.fps_error or "")
            rate_err_var.set(parsed.bitrate_error or "")
            if not parsed.is_valid:
                if parsed.width_error:
                    w_entry.focus_set()
                elif parsed.height_error:
                    h_entry.focus_set()
                elif parsed.fps_error:
                    fps_entry.focus_set()
                elif parsed.bitrate_error:
                    rate_entry.focus_set()
                return
            same_size = (
                original is not None
                and parsed.custom_width == original.width
                and parsed.custom_height == original.height
            )
            next_cfg = replace(
                cfg,
                short_edge=None,
                custom_width=None if same_size else parsed.custom_width,
                custom_height=None if same_size else parsed.custom_height,
                fps=parsed.fps,
                video_bps=parsed.video_bps,
                custom_values=True,
            )
            dlg.destroy()
            self._set_custom_config(next_cfg)

        btns = ttk.Frame(body)
        btns.pack(fill=X)
        ttk.Button(btns, text="Cancelar", command=dlg.destroy).pack(side=RIGHT)
        ttk.Button(btns, text="Aplicar", style="Execute.TButton", command=apply).pack(side=RIGHT, padx=(0, 6))
        dlg.bind("<Return>", lambda _e: apply())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        w_entry.focus_set()

    def open_manual_bitrate_dialog(self) -> None:
        if self.is_busy() or self.config is None:
            return
        cfg = self.config
        if self.is_batch_mode:
            metas = [m for _, m in self._valid_batch_items()]
            refs = [r for r in (vc.reference_bps(m) for m in metas) if r]
            max_bps = None if cfg.custom_values else (max(refs) if refs else None)
        else:
            if self.source_meta is None:
                return
            max_bps = None if cfg.custom_values else vc.reference_bps(self.source_meta)
        max_kbps = max(1, max_bps // 1000) if max_bps else vc.MAX_CUSTOM_VIDEO_KBPS

        dlg = Toplevel(self.root)
        dlg.title("Bitrate de vídeo em kbps")
        dlg.configure(background="#f4f7f6")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        body = ttk.Frame(dlg, padding=14)
        body.pack(fill=BOTH, expand=True)
        hint = f"Máximo do original: {max_kbps} kbps" if max_bps else f"Limite: 1 a {max_kbps} kbps"
        ttk.Label(body, text=f"Informe o bitrate desejado em kbps ({hint}):").pack(anchor="w", pady=(0, 6))
        val_var = StringVar(master=dlg, value=str(max(1, cfg.video_bps // 1000)) if cfg.video_bps else "")
        entry = ttk.Entry(body, textvariable=val_var, width=22)
        entry.pack(fill=X, pady=(0, 4))
        err_var = StringVar(master=dlg, value="")
        ttk.Label(body, textvariable=err_var, foreground="#b3261e", font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 8))

        def cancel() -> None:
            dlg.destroy()
            self.render()

        def apply() -> None:
            try:
                kbps = int(val_var.get().strip())
            except ValueError:
                kbps = -1
            if not (1 <= kbps <= max_kbps):
                err_var.set(f"Informe um número inteiro entre 1 e {max_kbps} kbps.")
                entry.focus_set()
                return
            dlg.destroy()
            self._set_custom_config(replace(cfg, video_bps=kbps * 1000))

        btns = ttk.Frame(body)
        btns.pack(fill=X)
        ttk.Button(btns, text="Cancelar", command=cancel).pack(side=RIGHT)
        ttk.Button(btns, text="Aplicar", style="Execute.TButton", command=apply).pack(side=RIGHT, padx=(0, 6))
        dlg.protocol("WM_DELETE_WINDOW", cancel)
        dlg.bind("<Return>", lambda _e: apply())
        dlg.bind("<Escape>", lambda _e: cancel())
        entry.focus_set()

    # -----------------------------------------------------------------------
    # Renderizacao de estado, estimativa e fila batch
    # -----------------------------------------------------------------------

    def render(self) -> None:
        busy = self.is_busy()
        self.select_button.configure(state="disabled" if busy else "normal")
        if self.is_batch_mode:
            self._render_batch(busy)
        else:
            self._render_single(busy)
        self._update_parallel_controls(choose_automatically=True)
        self.root.after_idle(self._sync_sidebar_scroll)

    def _disable_all_controls(self, message: str) -> None:
        self._style_presets(enabled=False, enc_available=False)
        self._syncing_combos = True
        try:
            for combo, var in (
                (self.resolution_combo, self.resolution_var),
                (self.fps_combo, self.fps_var),
                (self.bitrate_combo, self.bitrate_var),
                (self.codec_combo, self.codec_var),
                (self.audio_combo, self.audio_var),
                (self.speed_combo, self.speed_var),
            ):
                combo.configure(values=(), state="disabled")
                var.set("")
        finally:
            self._syncing_combos = False
        self.estimate_var.set(message)

    def _render_single(self, busy: bool) -> None:
        self._set_workspace_mode("single")
        self._batch_plan = None
        meta = self.source_meta
        cfg = self.config
        has_source = meta is not None and cfg is not None
        caps = self.current_caps()

        if not has_source:
            if not self.probing and self.input_path is None:
                self.source_title_label.pack_forget()
                self.source_title_var.set("")
                self.source_info_var.set("Nenhum vídeo selecionado.")
            elif self.source_title_var.get():
                if not self.source_title_label.winfo_manager():
                    self.source_title_label.pack(fill=X, before=self.source_info_label, pady=(0, 2))
            self._disable_all_controls("Selecione um vídeo para visualizar a estimativa.")
            return

        assert meta is not None and cfg is not None
        sizes = vc.resolutions(meta)
        selected = vc.target_resolution(meta, cfg)
        copy = vc.copies_video(meta, cfg)
        duration_s = (meta.duration_ms or 0) / 1000.0
        active_enc = None
        if copy:
            enc_available = True
        else:
            try:
                active_enc = caps.encoder(
                    cfg.codec, duration_s=duration_s, width=selected.width, height=selected.height,
                )
            except (RuntimeError, ValueError):
                active_enc = None
            enc_available = active_enc is not None

        file_name = self.input_path.name if self.input_path else "Vídeo"
        self.source_title_var.set(file_name)
        if not self.source_title_label.winfo_manager():
            self.source_title_label.pack(fill=X, before=self.source_info_label, pady=(0, 2))
        self.source_info_var.set(vc.format_original_details(meta, file_name))

        self._style_presets(enabled=not busy, enc_available=enc_available)

        self._resolution_choices = sizes
        self._batch_resolution_choices = []
        self._fps_choices = vc.frame_rates(meta)
        self._bitrate_choices = vc.bitrates(meta, cfg)
        self._codec_choices = vc.codecs(meta, caps)
        self._audio_choices = vc.audio_options(meta, caps)
        self._speed_choices = list(vc.Speed)

        est = vc.estimate(meta, cfg, caps)

        self._syncing_combos = True
        try:
            res_labels = [vc.format_resolution_label(item) for item in self._resolution_choices]
            self.resolution_combo.configure(values=res_labels, state="readonly" if (not busy and enc_available) else "disabled")
            if cfg.custom_width is not None and cfg.custom_height is not None:
                self.resolution_var.set(vc.format_resolution_label(selected, custom=True))
            else:
                self.resolution_var.set(vc.format_resolution_label(selected))

            fps_labels = [vc.format_fps_label(meta, item) for item in self._fps_choices]
            self.fps_combo.configure(values=fps_labels, state="readonly" if (not busy and enc_available) else "disabled")
            if cfg.fps is not None and cfg.fps not in self._fps_choices:
                self.fps_var.set(f"{cfg.fps} FPS (Custom)")
            else:
                self.fps_var.set(vc.format_fps_label(meta, cfg.fps))

            rate_labels = [
                vc.format_bitrate_option_label(meta, cfg, idx, val)
                for idx, val in enumerate(self._bitrate_choices)
            ] + [_CUSTOM_BITRATE_OPTION]
            self.bitrate_combo.configure(values=rate_labels, state="readonly" if (not busy and enc_available) else "disabled")
            self.bitrate_var.set(vc.format_bitrate_summary(meta, cfg, est.video_bps))

            codec_labels = [vc.format_codec_label(item) for item in self._codec_choices]
            self.codec_combo.configure(values=codec_labels, state="readonly" if not busy else "disabled")
            self.codec_var.set(vc.format_codec_label(cfg.codec))

            audio_labels = [vc.format_audio_label(item) for item in self._audio_choices]
            self.audio_combo.configure(values=audio_labels, state="readonly" if not busy else "disabled")
            self.audio_var.set(vc.format_audio_label(cfg.audio))

            speed_labels = [vc.format_speed_label(item) for item in self._speed_choices]
            speed_ok = not busy and not copy and vc.encoder_supports_speed(active_enc)
            self.speed_combo.configure(values=speed_labels, state="readonly" if speed_ok else "disabled")
            self.speed_var.set(vc.format_speed_label(cfg.speed))
        finally:
            self._syncing_combos = False

        self.estimate_var.set(vc.format_estimate_summary(meta, cfg, caps, est))

    def _render_batch(self, busy: bool) -> None:
        self._set_workspace_mode("batch")
        self.source_title_label.pack_forget()
        self.source_title_var.set("")

        for btn in (self.batch_add_button, self.batch_remove_button, self.batch_clear_button):
            btn.configure(state="disabled" if busy else "normal")

        self._batch_plan = None
        valid_items = self._valid_batch_items()
        metas = [m for _, m in valid_items]
        total_selected = len(self.input_paths)
        self.batch_header_var.set(f"Fila de conversão ({total_selected} vídeos)")

        if self.probing:
            self.source_info_var.set(f"Lendo {total_selected} vídeos…")
            self._disable_all_controls("Lendo metadados do lote…")
            self._refresh_batch_tree(plan_by_path={})
            return

        if not metas or self.config is None:
            if self._config_error:
                self.source_info_var.set(f"Vídeos selecionados: {total_selected}\nErro: {self._config_error}")
                self._disable_all_controls(f"Conversão indisponível: {self._config_error}")
            else:
                self.source_info_var.set(f"Vídeos selecionados: {total_selected}\nNenhum vídeo válido lido.")
                self._disable_all_controls("Nenhum vídeo válido para converter.")
            self._refresh_batch_tree(plan_by_path={})
            return

        cfg = self.config
        caps = self.current_caps()
        try:
            batch_est = vc.plan_batch(metas, caps, cfg, preset=self.active_preset)
        except (RuntimeError, ValueError) as exc:
            self._batch_plan = None
            self._refresh_batch_tree(plan_by_path={})
            self._disable_all_controls(f"Conversão indisponível: {exc}")
            return
        self._batch_plan = batch_est

        self.source_info_var.set(vc.format_batch_info(metas))

        item_encoders = [item.encoder_name for item in batch_est.items if not item.is_copy]
        any_recode = any(not item.is_copy for item in batch_est.items)
        enc_available = all(bool(enc) for enc in item_encoders)

        self._style_presets(enabled=not busy, enc_available=enc_available)

        self._resolution_choices = []
        self._batch_resolution_choices = vc.batch_resolutions(metas)
        self._fps_choices = vc.batch_frame_rates(metas)
        self._bitrate_choices = vc.batch_bitrates(metas, cfg)
        self._codec_choices = vc.batch_codecs(metas, caps)
        self._audio_choices = vc.batch_audio_options(metas, caps)
        self._speed_choices = list(vc.Speed)

        self._syncing_combos = True
        try:
            res_labels = [vc.format_batch_resolution_label(edge) for edge in self._batch_resolution_choices]
            self.resolution_combo.configure(values=res_labels, state="readonly" if (not busy and enc_available) else "disabled")
            if cfg.custom_width is not None and cfg.custom_height is not None:
                self.resolution_var.set(
                    vc.format_batch_resolution_label(None, custom_dims=(cfg.custom_width, cfg.custom_height))
                )
            else:
                self.resolution_var.set(vc.format_batch_resolution_label(cfg.short_edge))

            fps_labels = [vc.format_batch_fps_label(rate) for rate in self._fps_choices]
            self.fps_combo.configure(values=fps_labels, state="readonly" if (not busy and enc_available) else "disabled")
            if cfg.fps is not None and cfg.fps not in self._fps_choices:
                self.fps_var.set(vc.format_batch_fps_label(cfg.fps, custom=True))
            else:
                self.fps_var.set(vc.format_batch_fps_label(cfg.fps))

            rate_labels = [
                vc.format_batch_bitrate_option_label(idx, val)
                for idx, val in enumerate(self._bitrate_choices)
            ] + [_CUSTOM_BITRATE_OPTION]
            self.bitrate_combo.configure(values=rate_labels, state="readonly" if (not busy and enc_available) else "disabled")
            self.bitrate_var.set(vc.format_batch_bitrate_summary(cfg))

            codec_labels = [vc.format_codec_label(item) for item in self._codec_choices]
            self.codec_combo.configure(values=codec_labels, state="readonly" if not busy else "disabled")
            self.codec_var.set(vc.format_codec_label(cfg.codec))

            audio_labels = [vc.format_audio_label(item) for item in self._audio_choices]
            self.audio_combo.configure(values=audio_labels, state="readonly" if not busy else "disabled")
            self.audio_var.set(vc.format_audio_label(cfg.audio))

            speed_labels = [vc.format_speed_label(item) for item in self._speed_choices]
            speed_ok = not busy and any_recode and all(
                vc.encoder_supports_speed(enc) for enc in item_encoders if enc
            )
            self.speed_combo.configure(values=speed_labels, state="readonly" if speed_ok else "disabled")
            self.speed_var.set(vc.format_speed_label(cfg.speed))
        finally:
            self._syncing_combos = False

        self.estimate_var.set(vc.format_batch_estimate_summary(batch_est, shared_config=cfg))

        plan_by_path = {path: item for (path, _), item in zip(valid_items, batch_est.items)}
        if not self.panel.running:
            self._refresh_batch_tree(plan_by_path=plan_by_path)

    def _refresh_batch_tree(self, *, plan_by_path: dict[Path, vc.BatchItemPlan]) -> None:
        selected_paths = {
            key for key, iid in self._batch_row_by_key.items()
            if iid in self.batch_tree.selection()
        }
        for iid in self.batch_tree.get_children():
            self.batch_tree.delete(iid)
        self._batch_row_by_key.clear()
        self._batch_item_meta_text.clear()

        for idx, path in enumerate(self.input_paths):
            key = str(path)
            iid = f"item_{idx}"
            self._batch_row_by_key[key] = iid
            meta = self.source_metas.get(path)
            probe_err = self.probe_errors.get(path)
            plan = plan_by_path.get(path)

            if probe_err:
                orig_txt = "—"
                target_txt = "—"
                status_txt = f"Erro: {probe_err[:60]}"
                tag = "failed"
                detail = f"{path.name} — Erro ao ler: {probe_err}"
            elif meta is None:
                orig_txt = "Lendo…"
                target_txt = "—"
                status_txt = "Lendo…"
                tag = "pending"
                detail = str(path)
            else:
                orig_res = vc.resolutions(meta)[0]
                fps_s = f"{vc.format_decimal(meta.fps)}fps" if (meta.fps and meta.fps > 0) else "—"
                size_s = vc.format_bytes(meta.size_bytes) if meta.size_bytes is not None else "—"
                orig_txt = f"{orig_res.width}×{orig_res.height} · {fps_s} · {size_s}"
                if plan is not None:
                    out_res = plan.target_resolution
                    out_fps = f"{plan.config.fps}fps" if plan.config.fps is not None else fps_s
                    out_size = f"~{vc.format_bytes(plan.estimate.bytes)}" if plan.estimate.bytes is not None else "—"
                    if plan.is_copy:
                        target_txt = f"{out_res.width}×{out_res.height} · cópia"
                    else:
                        target_txt = f"{out_res.width}×{out_res.height} · {out_fps} · {out_size}"
                    if key in self._batch_errors:
                        status_txt = f"Erro: {self._batch_errors[key][:55]}"
                        tag = "failed"
                        detail = f"{path.name} — Erro: {self._batch_errors[key]}"
                    elif key in self._batch_outputs:
                        out_p = self._batch_outputs[key]
                        out_sz = out_p.stat().st_size if out_p.is_file() else 0
                        status_txt = f"Concluído ({vc.format_bytes(out_sz)})"
                        tag = "done"
                        detail = f"{path.name} → {out_p.name} ({vc.format_bytes(out_sz)})"
                    elif plan.adaptations:
                        status_txt = "Adaptado"
                        tag = "adapted"
                        detail = f"{path.name} · Adaptações: {', '.join(plan.adaptations)}"
                    else:
                        status_txt = "Aguardando"
                        tag = "pending"
                        detail = f"{path.name} · {vc.format_codec_short(meta.video_codec)} → {plan.encoder_name or '—'}"
                else:
                    target_txt = "—"
                    status_txt = "Aguardando"
                    tag = "pending"
                    detail = str(path)

            self.batch_tree.insert("", "end", iid=iid, values=(path.name, orig_txt, target_txt, status_txt), tags=(tag,))
            self._batch_item_meta_text[iid] = detail
            if key in selected_paths:
                self.batch_tree.selection_add(iid)
        self._on_batch_tree_select()

    def _update_batch_row(self, path_key: str, *, status: str, tag: str, detail: str | None = None) -> None:
        iid = self._batch_row_by_key.get(path_key)
        if not iid or not self.batch_tree.exists(iid):
            return
        vals = list(self.batch_tree.item(iid, "values"))
        if len(vals) >= 4:
            vals[3] = status
            self.batch_tree.item(iid, values=vals, tags=(tag,))
        if detail is not None:
            self._batch_item_meta_text[iid] = detail
            if iid in self.batch_tree.selection():
                self.batch_detail_var.set(detail)

    def _on_batch_tree_select(self) -> None:
        sel = self.batch_tree.selection()
        if sel:
            self.batch_detail_var.set(self._batch_item_meta_text.get(sel[0], ""))
            return
        if self._batch_plan is not None:
            adapted = sum(1 for item in self._batch_plan.items if item.adaptations)
            if adapted > 0:
                self.batch_detail_var.set(
                    f"{adapted} vídeo(s) adaptados automaticamente às características originais (clique em um item para ver)."
                )
                return
        self.batch_detail_var.set("")

    def _open_selected_batch_output(self) -> None:
        sel = self.batch_tree.selection()
        if not sel:
            return
        iid = sel[0]
        for key, row_id in self._batch_row_by_key.items():
            if row_id == iid and key in self._batch_outputs:
                out_path = self._batch_outputs[key]
                if out_path.is_file():
                    self._open_file(out_path)
                return

    def _style_presets(self, *, enabled: bool, enc_available: bool) -> None:
        for key, btn in self.preset_buttons.items():
            active = enabled and self.active_preset == key
            if not enabled:
                bg, fg, border, font = "#eef2f1", "#9aa5a3", "#d7e1dc", ("Segoe UI", 8)
            elif active:
                bg, fg, border, font = "#dceee6", "#193d32", "#286c60", ("Segoe UI Semibold", 8)
            else:
                bg, fg, border, font = "#ffffff", "#243230", "#c9d4d0", ("Segoe UI", 8)
            btn.configure(
                background=bg, foreground=fg, highlightbackground=border, font=font,
                cursor="hand2" if enabled else "arrow",
            )
        custom_enabled = enabled and enc_available
        custom_active = custom_enabled and self.active_preset is None
        if not custom_enabled:
            bg, fg, font = "#eef2f1", "#9aa5a3", ("Segoe UI", 8)
        elif custom_active:
            bg, fg, font = "#dceee6", "#193d32", ("Segoe UI Semibold", 8)
        else:
            bg, fg, font = "#ffffff", "#243230", ("Segoe UI", 8)
        self.custom_preset_button.configure(
            background=bg, foreground=fg, font=font,
            cursor="hand2" if custom_enabled else "arrow",
        )

    def _parallel_profile(
        self, caps: vc.EncoderCaps, parallel: vc.ParallelConfig, cores: int, logical: int,
    ) -> tuple[str, list[tuple[str, vc.ThreadSettings]]]:
        candidates = self._parallel_candidates()
        encoders = [self._conversion_encoder(meta, cfg, caps) for meta, cfg in candidates]
        dominant_hw = next((enc for enc in encoders if vc.is_hardware_encoder(enc)), None)
        files = vc.resolve_parallel_file_workers(parallel, cores, len(candidates), encoder=dominant_hw)
        rows: list[tuple[str, vc.ThreadSettings]] = []
        segment_counts: set[int] = set()
        for (meta, cfg), encoder in zip(candidates, encoders):
            mode = vc.ConversionMode.SINGLE
            count = 1
            if files >= 2:
                mode, count = vc.ConversionMode.FILES, files
            elif not parallel.by_files and vc.can_use_parallel(meta, caps, cfg, parallel, cores):
                count = vc.resolve_target_segments(parallel, cores, encoder=encoder)
                mode = vc.ConversionMode.SEGMENTS
                segment_counts.add(count)
            if encoder and encoder != "copy":
                row = (encoder, vc.conversion_thread_settings(
                    encoder, mode, cores, logical, count, overrides=parallel.threads,
                ))
                if row not in rows:
                    rows.append(row)
        if files >= 2:
            strategy = f"Por arquivos · {files} processos"
        elif segment_counts:
            low, high = min(segment_counts), max(segment_counts)
            counts = str(high) if low == high else f"{low}–{high}"
            strategy = f"Por trechos · {counts} processos"
        else:
            strategy = "Sequencial · 1 processo"
        return strategy, rows

    @staticmethod
    def _format_thread_profile(encoder: str, settings: vc.ThreadSettings) -> str:
        gpu = vc.is_hardware_encoder(encoder)
        decoder = settings.decoder if settings.decoder is not None else "auto"
        output = "—" if gpu else settings.encoder if settings.encoder is not None else "auto"
        filters = settings.filters if settings.filters is not None else "auto"
        return (f"{'GPU' if gpu else 'CPU'} {encoder}: -threads entrada {decoder} · saída {output} · "
                f"-filter_threads {filters}")

    def _update_parallel_controls(self, *, choose_automatically: bool = False) -> None:
        busy = self.is_busy()
        caps = self.current_caps()
        candidates = self._parallel_candidates()
        can_use_files = len(candidates) >= 2
        cores = physical_cpu_count()
        logical = os.cpu_count() or cores
        eligible = False
        recommended = vc.ParallelConfig()
        try:
            eligible = self._parallel_eligible(candidates, caps)
            recommended = self._recommended_parallel(caps, cores)
        except (RuntimeError, ValueError):
            pass
        if choose_automatically and self.parallel_auto_var.get() and not busy:
            self.parallel_var.set(recommended.enabled)
            self.parallel_by_files_var.set(recommended.by_files)
        self.parallel_auto_check.configure(state="disabled" if busy else "normal")
        self.parallel_check.configure(state="normal" if (not busy and eligible) else "disabled")
        parallel_on = eligible and bool(self.parallel_var.get())
        show_by_files = can_use_files and parallel_on
        if not show_by_files and not self.probing:
            self.parallel_by_files_var.set(False)
        if show_by_files:
            if not self.parallel_by_files_row.winfo_manager():
                self.parallel_by_files_row.grid()
            self.parallel_by_files_check.configure(state="normal" if not busy else "disabled")
        else:
            self.parallel_by_files_row.grid_remove()
        self.parallel_count_label_var.set(
            "Arquivos" if (show_by_files and self.parallel_by_files_var.get()) else "Trechos"
        )
        if parallel_on:
            if not self.parallel_segments_frame.winfo_manager():
                self.parallel_segments_frame.pack(side=LEFT)
            self.parallel_segments_entry.configure(state="normal" if not busy else "disabled")
        else:
            self.parallel_segments_frame.pack_forget()

        error = self.parallel_count_error()
        self.parallel_segments_entry.state(["invalid" if error else "!invalid"])
        self.parallel_feedback_label.configure(foreground="#b3261e" if error else "")
        if parallel_on:
            self.parallel_feedback_var.set(error or f"1–{vc.MAX_CONVERSION_PROCESSES} · vazio = padrão")
            self.parallel_feedback_label.grid()
        else:
            self.parallel_feedback_label.grid_remove()

        try:
            default = self._parallel_profile(caps, recommended, cores, logical)
            active = self._parallel_profile(caps, self.current_parallel_config(), cores, logical)
        except (RuntimeError, ValueError):
            default = ("Indisponível", [])
            active = ("Indisponível", [])
        if active[1]:
            self.threads_button.pack(side=RIGHT)
            self.threads_button.configure(state="disabled" if busy else "normal")
        else:
            self.threads_button.pack_forget()
        summary: list[str] = []
        if candidates:
            summary.append(f"Padrão: {default[0]}")
            summary.extend(self._format_thread_profile(*row) for row in default[1])
            if error:
                summary.append("Ativo: contagem inválida")
            elif active != default:
                summary.append(f"Ativo: {active[0]}")
                summary.extend(self._format_thread_profile(*row) for row in active[1])
        self.parallel_summary_var.set("\n".join(summary))


    def _clear_result(self) -> None:
        self.last_output_path = None
        self.last_stats_text = ""
        if hasattr(self, "result_card") and self.result_card.winfo_manager():
            self.result_card.pack_forget()
        self.batch_progress_var.set(0)
        self.batch_progress_text_var.set("")
        self.root.after_idle(self._sync_sidebar_scroll)

    def _show_result(self, output_path: Path, stats_text: str) -> None:
        self.last_output_path = output_path
        self.last_stats_text = stats_text
        self.result_title_var.set(f"Concluído — {output_path.name}")
        lines = [ln for ln in stats_text.splitlines() if ln.strip()]
        notices = [ln for ln in lines[5:] if ln.startswith("Recuperação:")]
        self.result_stats_var.set("\n".join(lines[:5] + notices))
        self.open_output_file_button.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.open_output_folder_button.grid(row=0, column=1, columnspan=1, sticky="ew")
        if not self.result_card.winfo_manager():
            self.result_card.pack(fill=X, pady=(0, 4))
        self.root.after_idle(self._sync_sidebar_scroll)

    def _show_batch_result(self, summary_text: str, last_output: Path | None) -> None:
        # O consolidado do lote usa o mesmo quadro verde da lateral esquerda,
        # fixo no bottom (result_pin), como na conversao individual — mas sem
        # o botao "Abrir video" (abriria so o ultimo arquivo do lote).
        self.last_output_path = last_output
        self.last_stats_text = summary_text
        self.result_title_var.set("Concluído — lote")
        self.result_stats_var.set(summary_text)
        self.open_output_file_button.grid_forget()
        self.open_output_folder_button.grid(row=0, column=0, columnspan=2, sticky="ew")
        if not self.result_card.winfo_manager():
            self.result_card.pack(fill=X, pady=(0, 4))
        self.root.after_idle(self._sync_sidebar_scroll)

    @staticmethod
    def _open_file(path: Path) -> None:
        try:
            if os.name == "nt":
                os.startfile(path)
            else:
                webbrowser.open(path.as_uri())
        except Exception as exc:
            messagebox.showerror("Converter Vídeos", f"Não foi possível abrir o vídeo:\n{exc}")

    def open_last_output_file(self) -> None:
        path = self.last_output_path
        if path is None or not path.is_file():
            return
        self._open_file(path)

    def open_last_output_folder(self) -> None:
        path = self.last_output_path
        folder = path.parent if path is not None else self.panel.output_dir
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(folder)
            else:
                webbrowser.open(folder.as_uri())
        except Exception as exc:
            messagebox.showerror("Converter Vídeos", f"Não foi possível abrir a pasta:\n{exc}")

    # -----------------------------------------------------------------------
    # Snapshot e execucao (worker fora da UI thread — individual e batch)
    # -----------------------------------------------------------------------

    def capture_worker_snapshot(self) -> dict[str, Any]:
        """Captura todo o estado da UI thread em valores JSON puros para o worker/recovery."""
        if error := self.parallel_count_error():
            raise ValueError(error)
        self._cancel_keyframe_scan()
        cfg = self.config
        meta = self.source_meta
        parallel = self.current_parallel_config()
        paths = list(self.input_paths) if self.input_paths else ([self.input_path] if self.input_path else [])
        metas_dict = {str(p): vc.meta_to_dict(m) for p, m in self.source_metas.items()}
        if meta is not None and self.input_path is not None and str(self.input_path) not in metas_dict:
            metas_dict[str(self.input_path)] = vc.meta_to_dict(meta)
        return {
            "convert_input": str(self.input_path) if self.input_path else (str(paths[0]) if paths else ""),
            "convert_inputs": [str(p) for p in paths],
            "convert_meta": vc.meta_to_dict(meta) if meta is not None else None,
            "convert_metas": metas_dict,
            "convert_config": vc.config_to_dict(cfg) if cfg is not None else None,
            "convert_preset": self.active_preset.name if self.active_preset is not None else None,
            "convert_parallel_enabled": parallel.enabled,
            "convert_parallel_segments": parallel.requested_segments,
            "convert_parallel_by_files": parallel.by_files,
            "convert_threads": vc.thread_overrides_to_dict(parallel.threads),
            "convert_keyframes_ms": list(self._cached_keyframes_ms) if self._cached_keyframes_ms is not None else None,
            "convert_keyframes_scanned": bool(self._keyframes_scanned),
            "convert_aac_available": bool(getattr(self.panel, "aac_encoder_available", True)),
        }

    def _allocate_unique_output(self, source: Path, reserved_lower: set[str]) -> Path:
        """Aloca destino unico na pasta de saida sem sobrescrever nem colidir no lote."""
        base_stem = vc.build_output_stem(source.name)
        output_dir = self.panel.output_dir
        job = getattr(self.panel, "recovery_job", None)
        stem = base_stem
        index = 2
        while True:
            candidate = output_dir / f"{stem}.mp4"
            if job is not None:
                allocation_key = "output:" + str(output_dir) + stem + ".mp4"
                if allocation_key in (job.state.get("paths") or {}):
                    candidate = job.allocate(allocation_key, lambda: candidate)
                    key = str(candidate).lower()
                    if key not in reserved_lower:
                        reserved_lower.add(key)
                        return candidate
                    stem = f"{base_stem}_{index}"
                    index += 1
                    continue
            key = str(candidate).lower()
            if key not in reserved_lower and not candidate.exists():
                reserved_lower.add(key)
                return self.panel._recoverable_output(output_dir, stem, ".mp4")
            stem = f"{base_stem}_{index}"
            index += 1

    def run_worker(self) -> None:
        """Executa a conversao individual ou em lote na thread de worker (sem tocar em Tk)."""
        options = getattr(self.panel, "worker_options", {}) or {}
        raw_inputs = options.get("convert_inputs") or []
        if raw_inputs:
            sources = [Path(p) for p in raw_inputs if p]
        else:
            raw_single = options.get("convert_input") or (
                str(self.panel.convert_input) if getattr(self.panel, "convert_input", None) else ""
            )
            sources = [Path(raw_single)] if raw_single else []
        if not sources:
            raise RuntimeError("Selecione pelo menos um vídeo para converter.")

        raw_enc_opts = options.get("encoder_options") or []
        enc_opts = tuple(options_from_tuples(raw_enc_opts)) if raw_enc_opts else tuple(self.panel.available_encoder_options)
        caps = vc.EncoderCaps(
            options=enc_opts,
            aac=bool(options.get("convert_aac_available", getattr(self.panel, "aac_encoder_available", True))),
            encoder_path=str(options.get("encoder_path") or ENCODER_PATH_GPU),
            encoder_advanced=str(options.get("encoder_advanced") or ENCODER_ADVANCED_AUTO),
        )
        parallel = vc.ParallelConfig(
            enabled=bool(options.get("convert_parallel_enabled", False)),
            requested_segments=options.get("convert_parallel_segments"),
            by_files=bool(options.get("convert_parallel_by_files", False)),
            threads=vc.thread_overrides_from_dict(options.get("convert_threads")),
        )
        raw_preset = options.get("convert_preset")
        preset: vc.Preset | None = None
        if isinstance(raw_preset, vc.Preset):
            preset = raw_preset
        elif isinstance(raw_preset, str) and raw_preset in vc.Preset.__members__:
            preset = vc.Preset[raw_preset]

        if len(sources) == 1:
            self._run_single_worker(sources[0], options=options, caps=caps, parallel=parallel)
        else:
            self._run_batch_worker(sources, options=options, caps=caps, parallel=parallel, preset=preset)

    def _run_single_worker(
        self,
        source: Path,
        *,
        options: dict[str, Any],
        caps: vc.EncoderCaps,
        parallel: vc.ParallelConfig,
    ) -> None:
        if not source.is_file():
            raise RuntimeError(f"Arquivo não encontrado: {source.name}")

        raw_meta = options.get("convert_meta")
        if isinstance(raw_meta, vc.VideoMeta):
            meta = raw_meta
        elif isinstance(raw_meta, dict):
            meta = vc.meta_from_dict(raw_meta)
        else:
            meta = self.probe_video_metadata(source)

        raw_cfg = options.get("convert_config")
        if isinstance(raw_cfg, vc.ConversionConfig):
            config = raw_cfg
        elif isinstance(raw_cfg, dict):
            config = vc.config_from_dict(raw_cfg)
        else:
            config = vc.build_preset(meta, caps, vc.Preset.CURRENT)

        cached_kfs = options.get("convert_keyframes_ms")
        kfs_scanned = bool(options.get("convert_keyframes_scanned", False))
        cpu_count = physical_cpu_count()

        is_copy = vc.copies_video(meta, config)
        use_parallel = vc.can_use_parallel(meta, caps, config, parallel, cpu_count)
        convert_label = "Copiando vídeo sem recodificar" if is_copy else "Convertendo vídeo"

        from ffmpeg_tools_panel import FfmpegTaskTracker
        initial_tasks = ["Preparando vídeo"] if use_parallel else ["Preparando vídeo", convert_label, "Validando arquivo MP4"]
        tracker = FfmpegTaskTracker(self.panel.app, initial_tasks)
        self.panel.task_tracker = tracker
        tracker.start("Preparando vídeo", 0)

        started_at = time.monotonic()
        self.panel.output_dir.mkdir(parents=True, exist_ok=True)
        final_output = self.panel._recoverable_output(self.panel.output_dir, vc.build_output_stem(source.name), ".mp4")
        work_dir = self.panel._work_directory("convert_video", self.panel.output_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        staged_output = work_dir / f"saida_{uuid.uuid4().hex}.mp4"

        try:
            if self.panel.cancel_event.is_set():
                raise Cancelled()

            result = self._execute_video_conversion(
                source=source,
                meta=meta,
                caps=caps,
                config=config,
                parallel=parallel,
                cpu_count=cpu_count,
                cached_keyframes_ms=cached_kfs,
                keyframes_scanned=kfs_scanned,
                work_dir=work_dir,
                staged_output=staged_output,
                tracker=tracker,
                convert_label=convert_label,
                use_parallel=use_parallel,
                prepare_label="Preparando vídeo",
                validate_label="Validando arquivo MP4",
            )
            if self.panel.cancel_event.is_set():
                raise Cancelled()

            self.panel._publish_completed_output(staged_output, final_output)
            tracker.complete("Validando arquivo MP4")

            elapsed_ms = max(1, int(round((time.monotonic() - started_at) * 1000.0)))
            final_size = final_output.stat().st_size
            output_meta = result["output_meta"]
            stats_text = vc.format_statistics(
                elapsed_ms=elapsed_ms,
                media_duration_ms=output_meta.duration_ms if (output_meta and output_meta.duration_ms) else meta.duration_ms,
                original_size_bytes=meta.size_bytes,
                output_size_bytes=final_size,
                ffmpeg_speed=result["ffmpeg_speed"],
                encoder_used=result["encoder_used"],
                used_cpu_fallback=result["used_cpu_fallback"],
                parallel_segments=result["parallel_segments"],
                parallel_workers=result["parallel_workers"],
                used_sequential_fallback=result["used_seq_fallback"],
                output_meta=output_meta,
            )
            if result["retry_count"]:
                stats_text += f"\nRecuperação: {result['retry_count']} nova(s) tentativa(s) de trecho."
                if result["worker_limit"] < result["parallel_workers"]:
                    stats_text += f" Concorrência reduzida de {result['parallel_workers']} para {result['worker_limit']}."
            self.panel._worker_custom_summary = stats_text
            self._post_ui(lambda p=final_output, s=stats_text: self._show_result(p, s))
        finally:
            if staged_output.exists():
                try:
                    staged_output.unlink()
                except OSError:
                    pass
            self.panel._remove_work_directory(work_dir)

    def _run_batch_worker(
        self,
        sources: list[Path],
        *,
        options: dict[str, Any],
        caps: vc.EncoderCaps,
        parallel: vc.ParallelConfig,
        preset: vc.Preset | None,
    ) -> None:
        raw_metas = options.get("convert_metas") or {}
        raw_cfg = options.get("convert_config")
        if isinstance(raw_cfg, vc.ConversionConfig):
            shared_cfg = raw_cfg
        elif isinstance(raw_cfg, dict):
            shared_cfg = vc.config_from_dict(raw_cfg)
        else:
            shared_cfg = vc.ConversionConfig(codec=vc.Codec.H264, audio=vc.AudioMode.COPY)

        from ffmpeg_tools_panel import FfmpegTaskTracker

        cpu_count = physical_cpu_count()
        total = len(sources)
        task_labels = [f"{idx}/{total} · {src.name}" for idx, src in enumerate(sources, start=1)]
        tracker = FfmpegTaskTracker(self.panel.app, task_labels)
        self.panel.task_tracker = tracker
        cancel_check = self.panel.cancel_event.is_set
        self._batch_outputs.clear()
        self._batch_errors.clear()
        self._post_ui(lambda: self._prepare_batch_ui_for_run(sources))
        started_at = time.monotonic()
        self.panel.output_dir.mkdir(parents=True, exist_ok=True)

        prepared: list[_BatchConversionItem] = []
        reserved: set[str] = set()
        failures: list[tuple[str, str]] = []
        encoders: list[str] = []
        last_output: Path | None = None
        total_media_ms = total_orig_bytes = total_out_bytes = 0
        file_retries = segment_retries = cpu_fallbacks = 0
        segment_worker_limit: int | None = None
        file_workers = current_limit = 1
        by_files = bool(parallel.enabled and parallel.by_files)
        progress_lock = threading.Lock()
        item_percents = dict.fromkeys(map(str, sources), 0)
        item_speeds: dict[str, float] = {}
        completed: set[str] = set()

        def progress(key: str, pct: int) -> tuple[int, int, float]:
            with progress_lock:
                item_percents[key] = pct
                if pct in (0, 100):
                    item_speeds.pop(key, None)
                return min(99, sum(item_percents.values()) // total), len(completed), sum(item_speeds.values())

        def fail(source: Path, task_label: str, error: Exception, item: _BatchConversionItem | None = None) -> None:
            key = str(source)
            reason = _conversion_error_line(error)
            self._batch_errors[key] = reason
            failures.append((source.name, reason))
            with progress_lock:
                completed.add(key)
            overall, _, _ = progress(key, 100)
            tracker.fail_task(task_label, reason)
            self.panel._append_log(f"Converter (lote) — erro em '{source.name}': {reason}")
            if item is not None:
                self.panel._discard_work_directory(item.staged.parent)
            self._post_ui(lambda: (
                self._update_batch_row(key, status=f"Erro: {reason[:55]}", tag="failed",
                                       detail=f"{source.name} — Erro: {reason}"),
                self.batch_progress_var.set(overall),
            ))

        def finish(item: _BatchConversionItem, result: dict[str, Any]) -> None:
            nonlocal total_media_ms, total_orig_bytes, total_out_bytes, last_output
            nonlocal segment_retries, segment_worker_limit, cpu_fallbacks
            if cancel_check():
                raise Cancelled()
            already_published = bool(result.get("already_published"))
            try:
                if already_published:
                    if not item.output.is_file() or item.output.stat().st_size <= 0:
                        raise RuntimeError("A saída publicada anteriormente não está mais disponível.")
                    out_bytes = item.output.stat().st_size
                else:
                    out_bytes = item.staged.stat().st_size
                    self.panel._publish_completed_output(item.staged, item.output)
            except Exception as exc:
                if cancel_check():
                    raise Cancelled() from exc
                fail(item.source, item.task_label, exc, item)
                return
            self.panel._discard_work_directory(item.staged.parent)
            self._batch_outputs[item.key] = last_output = item.output
            total_orig_bytes += item.meta.size_bytes or 0
            total_out_bytes += out_bytes
            total_media_ms += result["output_meta"].duration_ms or item.meta.duration_ms or 0
            if result["encoder_used"]:
                encoders.append(result["encoder_used"])
            cpu_fallbacks += int(result["used_cpu_fallback"])
            retried_segments = result.get("retry_count", 0)
            segment_retries += retried_segments
            if retried_segments:
                segment_worker_limit = result["worker_limit"]
            with progress_lock:
                completed.add(item.key)
            overall, done_now, speed = progress(item.key, 100)
            tracker.live(f"Velocidade combinada estimada: {speed:.1f}x" if speed > 0 else "")
            tracker.complete(item.task_label)
            saved_txt = ""
            if item.meta.size_bytes and item.meta.size_bytes > 0:
                diff = item.meta.size_bytes - out_bytes
                sign = "−" if diff >= 0 else "+"
                saved_txt = f" · {sign}{vc.format_decimal(abs(diff) * 100.0 / item.meta.size_bytes)}%"
            details = [f"{item.source.name} → {item.output.name} ({vc.format_bytes(out_bytes)}{saved_txt})", *item.notes]
            if result["used_cpu_fallback"]:
                details.append("recuperado na CPU")
            self._post_ui(lambda: (
                self._update_batch_row(item.key, status=f"Concluído ({vc.format_bytes(out_bytes)}{saved_txt})",
                                       tag="done", detail=" · ".join(details)),
                self.batch_progress_var.set(overall),
                self.batch_progress_text_var.set(f"{done_now}/{total} finalizado(s)"),
            ))

        def requeue(item: _BatchConversionItem, error: Exception, old_limit: int, new_limit: int) -> None:
            nonlocal file_retries, current_limit
            file_retries += 1
            current_limit = new_limit
            progress(item.key, 0)
            note = f"{item.source.name} voltou à fila ({_conversion_error_line(error)})."
            if new_limit < old_limit:
                note += f" Arquivos simultâneos: {old_limit} → {new_limit}."
            tracker.start(item.task_label, 0, "na fila para nova tentativa")
            tracker.live(note)
            self.panel._append_log(note)
            self._post_ui(lambda: self._update_batch_row(item.key, status="Na fila para nova tentativa",
                                                         tag="pending", detail=note))

        def convert(item: _BatchConversionItem, workers: int, attempt: int) -> dict[str, Any]:
            if cancel_check():
                raise Cancelled()
            job = getattr(self.panel, "recovery_job", None)
            if job is not None and job.is_published(item.output):
                tracker.start(item.task_label, 100, "já publicado")
                return {
                    "encoder_used": item.encoder, "used_cpu_fallback": False,
                    "used_seq_fallback": False, "ffmpeg_speed": None,
                    "parallel_segments": None, "parallel_workers": None,
                    "worker_limit": None, "retry_count": 0,
                    "output_meta": item.meta, "already_published": True,
                }
            item.staged.parent.mkdir(parents=True, exist_ok=True)
            detail = f"Tentativa {attempt}" if attempt > 1 else ""
            tracker.start(item.task_label, 0, detail)
            self._post_ui(lambda: self._update_batch_row(item.key, status=detail or "Convertendo (0%)", tag="running"))
            progress_key = object()  # cada tentativa tem sua própria chave, nunca reutilizada por uma final

            def update_percent(pct: int) -> None:
                clamped = max(0, min(99, pct))
                overall, done_now, _ = progress(item.key, clamped)
                limit_text = f" · até {current_limit} arquivos simultâneos" if file_workers >= 2 else ""
                self.panel._set_status(f"Lote ({done_now}/{total}) — {overall}%", overall)
                self._post_ui_progress(lambda: (
                    self._update_batch_row(item.key, status=f"Convertendo ({clamped}%)", tag="running"),
                    self.batch_progress_var.set(overall),
                    self.batch_progress_text_var.set(f"{done_now}/{total} finalizado(s){limit_text}"),
                ), progress_key)

            def update_speed(speed: float) -> None:
                with progress_lock:
                    item_speeds[item.key] = speed
                    combined = sum(item_speeds.values())
                tracker.live(f"Velocidade combinada estimada: {combined:.1f}x")

            try:
                if by_files:
                    return self._run_sequential_with_cpu_fallback(
                        source=item.source, meta=item.meta, caps=caps, config=item.config,
                        staged_output=item.staged, tracker=tracker, task_label=item.task_label,
                        validate_label=None, progress_callback=update_percent, speed_callback=update_speed,
                        cpu_count=cpu_count, overrides=parallel.threads,
                        file_workers=workers, concurrent_process=file_workers >= 2,
                        defer_fallback=workers > 1 or (file_workers >= 2 and attempt == 1),
                        safer_threads=workers == 1 and attempt > 1, detail=detail,
                    )
                return self._execute_video_conversion(
                    source=item.source, meta=item.meta, caps=caps, config=item.config,
                    parallel=parallel, cpu_count=cpu_count, cached_keyframes_ms=None,
                    keyframes_scanned=False, work_dir=item.staged.parent, staged_output=item.staged, tracker=tracker,
                    convert_label=item.task_label, use_parallel=vc.can_use_parallel(item.meta, caps, item.config, parallel, cpu_count),
                    prepare_label=None, validate_label=None, progress_callback=update_percent,
                    segment_worker_limit=segment_worker_limit,
                )
            except Exception:
                self._discard_partial(item.staged)
                raise
            finally:
                with progress_lock:
                    item_speeds.pop(item.key, None)

        try:
            for idx, (source, label) in enumerate(zip(sources, task_labels), start=1):
                if cancel_check():
                    raise Cancelled()
                work = None
                try:
                    if not source.is_file():
                        raise FileNotFoundError(f"Arquivo não encontrado: {source.name}")
                    raw_meta = raw_metas.get(str(source))
                    if isinstance(raw_meta, vc.VideoMeta):
                        meta = raw_meta
                    elif isinstance(raw_meta, dict):
                        meta = vc.meta_from_dict(raw_meta)
                    else:
                        meta = self.probe_video_metadata(source)
                    item_cfg, notes = vc.adapt_config_for_video(meta, caps, shared_cfg, preset=preset)
                    output = self._allocate_unique_output(source, reserved)
                    work = self.panel._work_directory(f"convert_batch_{idx}", self.panel.output_dir)
                    encoder = self._conversion_encoder(meta, item_cfg, caps)
                    prepared.append(_BatchConversionItem(idx, source, label, meta, item_cfg, notes, output,
                                                         work / f"saida_{uuid.uuid4().hex}.mp4", encoder))
                except Cancelled:
                    raise
                except Exception as exc:
                    if cancel_check():
                        raise Cancelled() from exc
                    if work is not None:
                        self.panel._discard_work_directory(work)
                    fail(source, label, exc)

            batch_hw = next((item.encoder for item in prepared if vc.is_hardware_encoder(item.encoder)), None)
            file_workers = current_limit = vc.resolve_parallel_file_workers(
                parallel, cpu_count, len(prepared), hardware_encoder=batch_hw is not None, encoder=batch_hw,
            )
            if by_files and file_workers >= 2:
                self.panel._append_log(f"Converter (lote) — até {file_workers} arquivos simultâneos.")
                # Inicia os vídeos mais longos antes para reduzir a cauda do lote.
                ordered = sorted(prepared, key=lambda item: (-(item.meta.duration_ms or 0),
                                                            -(item.meta.size_bytes or 0), item.index))
                current_limit = run_adaptive_queue(
                    ordered, workers=file_workers, cancel_check=cancel_check, attempt=convert,
                    retryable=lambda item, error: (_is_retryable_conversion_failure(error)
                                                   or _is_hardware_conversion_failure(error, item.encoder)),
                    on_retry=requeue,
                    on_done=finish, on_failed=lambda item, exc: fail(item.source, item.task_label, exc, item),
                )
            else:
                for item in prepared:
                    try:
                        finish(item, convert(item, 1, 1))
                    except Cancelled:
                        raise
                    except Exception as exc:
                        if cancel_check():
                            raise Cancelled() from exc
                        fail(item.source, item.task_label, exc, item)
            if cancel_check():
                raise Cancelled()
        except Cancelled:
            for source in sources:
                key = str(source)
                if key not in completed:
                    self._post_ui(lambda k=key: self._update_batch_row(k, status="Cancelado", tag="cancelled"))
            raise
        finally:
            tracker.live("")
            for item in prepared:
                self.panel._remove_work_directory(item.staged.parent)

        succeeded = len(self._batch_outputs)
        failed = len(failures)
        stats_text = vc.format_batch_statistics(
            elapsed_ms=max(1, int(round((time.monotonic() - started_at) * 1000.0))),
            total_count=total, succeeded_count=succeeded, failed_count=failed, cancelled_count=0,
            media_duration_ms=total_media_ms, original_size_bytes=total_orig_bytes, output_size_bytes=total_out_bytes,
            encoders_used=encoders, parallel_files_workers=file_workers if file_workers >= 2 else None,
        )
        if file_retries:
            stats_text += f"\nRecuperação: {file_retries} nova(s) tentativa(s) de arquivo."
            if current_limit < file_workers:
                stats_text += f" Concorrência reduzida de {file_workers} para {current_limit}."
        if segment_retries:
            stats_text += f"\nRecuperação: {segment_retries} nova(s) tentativa(s) de trecho."
        if cpu_fallbacks:
            stats_text += f"\nFallback na CPU: {cpu_fallbacks} arquivo(s)."
        if failures:
            stats_text += "\nFalhas:\n" + "\n".join(f"• {name}: {msg}" for name, msg in failures)
        self.panel._worker_custom_summary = stats_text
        self._post_ui(lambda: (
            self.batch_progress_var.set(100),
            self.batch_progress_text_var.set(f"Lote concluído: {succeeded}/{total} convertido(s)"
                                            + (f" · {failed} falha(s)" if failed else "")),
            self._show_batch_result(stats_text, last_output),
        ))
        if succeeded == 0 and failed > 0:
            raise RuntimeError(f"Falha em todos os {failed} vídeo(s) do lote. Primeiro erro: {failures[0][1]}")

    def _prepare_batch_ui_for_run(self, sources: list[Path]) -> None:
        if self.result_card.winfo_manager():
            self.result_card.pack_forget()
        self.batch_progress_var.set(0)
        self.batch_progress_text_var.set(f"Iniciando conversão de {len(sources)} vídeos…")
        for src in sources:
            self._update_batch_row(str(src), status="Aguardando", tag="pending")

    def _execute_video_conversion(
        self,
        *,
        source: Path,
        meta: vc.VideoMeta,
        caps: vc.EncoderCaps,
        config: vc.ConversionConfig,
        parallel: vc.ParallelConfig,
        cpu_count: int,
        cached_keyframes_ms: list[int] | None,
        keyframes_scanned: bool,
        work_dir: Path,
        staged_output: Path,
        tracker: Any,
        convert_label: str,
        use_parallel: bool,
        prepare_label: str | None,
        validate_label: str | None,
        progress_callback=None,
        segment_worker_limit: int | None = None,
    ) -> dict[str, Any]:
        encoder_used: str | None = None
        used_cpu_fallback = False
        used_seq_fallback = False
        ffmpeg_speed: float | None = None
        parallel_segments: int | None = None
        parallel_workers: int | None = None
        output_meta: vc.VideoMeta | None = None
        retry_count = 0
        worker_limit = segment_worker_limit

        if use_parallel:
            try:
                p_result = self._run_parallel_conversion(
                    source=source,
                    meta=meta,
                    caps=caps,
                    config=config,
                    parallel=parallel,
                    cpu_count=cpu_count,
                    cached_keyframes_ms=cached_keyframes_ms,
                    keyframes_scanned=keyframes_scanned,
                    work_dir=work_dir,
                    staged_output=staged_output,
                    tracker=tracker,
                    prepare_label=prepare_label,
                    validate_label=validate_label,
                    progress_callback=progress_callback,
                    previous_limit=segment_worker_limit,
                )
                retry_count = p_result["retry_count"]
                worker_limit = p_result["worker_limit"]
                encoder_used = p_result["encoder_used"]
                parallel_segments = p_result["segments"]
                parallel_workers = p_result["workers"]
                output_meta = p_result["output_meta"]
            except Cancelled:
                raise
            except Exception as exc:
                if self.panel.cancel_event.is_set():
                    raise Cancelled() from exc
                self._discard_partial(staged_output)
                self._discard_parallel_parts(work_dir)
                queue_failure = exc if isinstance(exc, _SegmentQueueFailure) else None
                cause = queue_failure.cause if queue_failure else exc
                if _is_terminal_conversion_failure(cause):
                    raise
                if queue_failure:
                    retry_count = queue_failure.retry_count
                    worker_limit = queue_failure.worker_limit
                    parallel_workers = queue_failure.initial_workers
                used_seq_fallback = True
                reason = _conversion_error_line(exc)
                self.panel._append_log(
                    f"Conversão paralela não concluiu ({reason}); repetindo no modo sequencial."
                )
                tracker.live("")
                if prepare_label:
                    tracker.complete(prepare_label)
                seq_label = convert_label
                if prepare_label:
                    seq_label = (
                        "Convertendo vídeo (sem keyframes internos)"
                        if "keyframes internos" in reason.lower()
                        else "Fallback sequencial"
                    )
                    tracker.append([seq_label, validate_label or "Validando arquivo MP4"])
                s_result = self._run_sequential_with_cpu_fallback(
                    source=source,
                    meta=meta,
                    caps=caps,
                    config=config,
                    staged_output=staged_output,
                    tracker=tracker,
                    task_label=seq_label,
                    validate_label=validate_label,
                    progress_callback=progress_callback,
                    cpu_count=cpu_count, overrides=parallel.threads,
                    safer_threads=_is_retryable_conversion_failure(cause),
                )
                encoder_used = s_result["encoder_used"]
                used_cpu_fallback = s_result["used_cpu_fallback"]
                ffmpeg_speed = s_result["ffmpeg_speed"]
                output_meta = s_result["output_meta"]
        else:
            if prepare_label:
                tracker.complete(prepare_label)
            s_result = self._run_sequential_with_cpu_fallback(
                source=source,
                meta=meta,
                caps=caps,
                config=config,
                staged_output=staged_output,
                tracker=tracker,
                task_label=convert_label,
                validate_label=validate_label,
                progress_callback=progress_callback,
                cpu_count=cpu_count, overrides=parallel.threads,
            )
            encoder_used = s_result["encoder_used"]
            used_cpu_fallback = s_result["used_cpu_fallback"]
            ffmpeg_speed = s_result["ffmpeg_speed"]
            output_meta = s_result["output_meta"]

        return {
            "encoder_used": encoder_used,
            "used_cpu_fallback": used_cpu_fallback,
            "used_seq_fallback": used_seq_fallback,
            "ffmpeg_speed": ffmpeg_speed,
            "parallel_segments": parallel_segments,
            "parallel_workers": parallel_workers,
            "worker_limit": worker_limit,
            "retry_count": retry_count,
            "output_meta": output_meta,
        }

    @staticmethod
    def _conversion_encoder(meta: vc.VideoMeta, config: vc.ConversionConfig, caps: vc.EncoderCaps) -> str | None:
        if vc.copies_video(meta, config):
            return "copy"
        size = vc.target_resolution(meta, config)
        return caps.encoder(config.codec, duration_s=(meta.duration_ms or 0) / 1000.0,
                            width=size.width, height=size.height)

    @staticmethod
    def _discard_partial(path: Path) -> None:
        # Somente estágios próprios da conversão; nunca o arquivo original ou publicado.
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def _discard_parallel_parts(self, work_dir: Path) -> None:
        try:
            candidates = list(work_dir.glob("trechos_*"))
        except OSError:
            return
        for parts_dir in candidates:
            if parts_dir.is_symlink():
                continue
            is_junction = getattr(parts_dir, "is_junction", None)
            if is_junction is not None and is_junction():
                continue
            if parts_dir.is_dir():
                self.panel._discard_work_directory(parts_dir)

    def _run_sequential_with_cpu_fallback(
        self,
        *,
        source: Path,
        meta: vc.VideoMeta,
        caps: vc.EncoderCaps,
        config: vc.ConversionConfig,
        staged_output: Path,
        tracker: Any,
        task_label: str,
        cpu_count: int,
        overrides: vc.ThreadOverrides,
        validate_label: str | None = "Validando arquivo MP4",
        progress_callback=None,
        speed_callback=None,
        file_workers: int | None = None,
        concurrent_process: bool = False,
        defer_fallback: bool = False,
        safer_threads: bool = False,
        detail: str = "",
    ) -> dict[str, Any]:
        primary = self._conversion_encoder(meta, config, caps)
        duration_s = (meta.duration_ms or 0) / 1000.0
        mode = vc.ConversionMode.SINGLE if file_workers is None else vc.ConversionMode.FILES
        workers = file_workers or 1
        logical_cpu_count = os.cpu_count() or cpu_count

        def convert(selected_caps: vc.EncoderCaps, encoder: str | None, note: str, *, safe: bool = False):
            if safe and encoder and encoder != "copy":
                # Uma tentativa final isolada usa um orçamento pequeno mesmo com ajustes manuais altos.
                threads = _safe_retry_thread_settings(encoder, cpu_count)
            else:
                threads = vc.conversion_thread_settings(encoder, mode, cpu_count, logical_cpu_count,
                                                        workers, overrides=overrides)
            speed = self._run_single_ffmpeg(
                command=vc.conversion_arguments(
                    meta, selected_caps, config, str(source), str(staged_output),
                    ffmpeg_bin=str(self.panel._ffmpeg()), threads=threads,
                ),
                tracker=tracker, task_label=task_label, duration_s=duration_s, detail=note,
                progress_callback=progress_callback, speed_callback=speed_callback,
                concurrent_process=concurrent_process, finalize_task=False,
            )
            output_meta = self._validate_mp4_output(
                staged_output, config, tracker, validate_label=validate_label, meta=meta,
            )
            tracker.complete(task_label)
            return {"encoder_used": encoder, "used_cpu_fallback": selected_caps is not caps,
                    "ffmpeg_speed": speed, "output_meta": output_meta}

        if safer_threads and primary != "copy":
            detail = f"{detail} · threads reduzidas" if detail else "threads reduzidas"
        try:
            return convert(caps, primary, detail, safe=safer_threads)
        except Cancelled:
            raise
        except Exception as exc:
            if self.panel.cancel_event.is_set():
                raise Cancelled() from exc
            retryable = _is_retryable_conversion_failure(exc)
            hardware_failure = _is_hardware_conversion_failure(exc, primary)
            if defer_fallback and (retryable or hardware_failure):
                raise  # Primeiro voltar à fila no mesmo encoder, sem provocar nova pressão na CPU.
            if hardware_failure:
                fallback_caps = caps.with_cpu_fallback(config.codec)
                if fallback_caps is not None:
                    self._discard_partial(staged_output)
                    cpu_enc = self._conversion_encoder(meta, config, fallback_caps)
                    self.panel._log_encoder_choice(
                        f"{primary} falhou ({_conversion_error_line(exc)}); repetindo na CPU ({cpu_enc}) apenas neste arquivo."
                    )
                    return convert(fallback_caps, cpu_enc, "fallback CPU", safe=safer_threads or retryable)
            if (retryable and primary and primary != "copy" and workers == 1
                    and not safer_threads and overrides != vc.ThreadOverrides()):
                self._discard_partial(staged_output)
                self.panel._append_log(f"{source.name}: nova tentativa com menos threads ({_conversion_error_line(exc)}).")
                return convert(caps, primary, "nova tentativa com menos threads", safe=True)
            raise

    def _run_parallel_conversion(
        self,
        *,
        source: Path,
        meta: vc.VideoMeta,
        caps: vc.EncoderCaps,
        config: vc.ConversionConfig,
        parallel: vc.ParallelConfig,
        cpu_count: int,
        cached_keyframes_ms: list[int] | None,
        keyframes_scanned: bool,
        work_dir: Path,
        staged_output: Path,
        tracker: Any,
        prepare_label: str | None = "Preparando vídeo",
        validate_label: str | None = "Validando arquivo MP4",
        progress_callback=None,
        previous_limit: int | None = None,
    ) -> dict[str, Any]:
        duration_ms = meta.duration_ms or 0
        if duration_ms <= 0:
            raise RuntimeError("Duração desconhecida para processamento paralelo.")
        duration_s = duration_ms / 1000.0
        encoder = self._conversion_encoder(meta, config, caps)
        if not encoder or encoder == "copy":
            raise RuntimeError("Recodificação indisponível para este codec.")
        cancel_check = self.panel.cancel_event.is_set
        target_segments = vc.resolve_target_segments(parallel, cpu_count, encoder=encoder)
        if keyframes_scanned and cached_keyframes_ms is not None:
            keyframes_ms, scanned = cached_keyframes_ms, True
        else:
            keyframes_ms, scanned = self._extract_keyframes_ms(source, meta.video_index, cancel_check=cancel_check)
        if cancel_check():
            raise Cancelled()
        split_points = vc.select_keyframe_split_points(keyframes_ms, duration_ms, target_segments)
        if scanned and not split_points:
            raise RuntimeError("Vídeo sem keyframes internos para dividir em trechos.")

        # Não reutiliza arquivos de outra divisão (inclusive quando o app retomou uma tarefa).
        parts_dir = work_dir / f"trechos_{uuid.uuid4().hex}"
        segments_dir = parts_dir / "segments"
        encoded_dir = parts_dir / "encoded"
        segments_dir.mkdir(parents=True, exist_ok=True)
        encoded_dir.mkdir(parents=True, exist_ok=True)

        if prepare_label:
            tracker.complete(prepare_label)
        split_label = "Dividindo vídeo em trechos" if prepare_label else f"Dividindo {source.name}"
        self._run_single_ffmpeg(
            command=vc.parallel_split_arguments(
                meta=meta, input_path=str(source), output_pattern=str(segments_dir / "part_%05d.mkv"),
                split_points_sec=split_points, target_segments=target_segments, ffmpeg_bin=str(self.panel._ffmpeg()),
            ),
            tracker=tracker, task_label=split_label, duration_s=duration_s, detail="",
            progress_callback=(lambda p: progress_callback(int(p * 0.1))) if progress_callback else None,
        )
        segments = sorted(p for p in segments_dir.glob("part_*.mkv") if p.is_file() and p.stat().st_size > 0)
        if len(segments) < 2:
            raise RuntimeError("A divisão por keyframes não gerou trechos suficientes.")
        worker_count = min(target_segments, len(segments), previous_limit or target_segments)
        logical_cpu_count = os.cpu_count() or cpu_count
        if len(segments) < target_segments:
            self.panel._append_log(f"Modo paralelo ajustado: {len(segments)} trecho(s) utilizável(is) de {target_segments}.")
        if worker_count < min(target_segments, len(segments)):
            self.panel._append_log(f"{source.name}: usando até {worker_count} processos após recuperação no lote.")
        prefix = "Convertendo trecho" if prepare_label else f"{source.name} · trecho"
        labels = [f"{prefix} {idx + 1}" for idx in range(len(segments))]
        concat_label = "Juntando vídeo final" if prepare_label else f"Juntando {source.name}"
        tracker.append(labels + [concat_label] + ([validate_label] if validate_label else []))

        durations: dict[int, float] = {}
        speeds: dict[int, float] = {}
        percents: dict[int, int] = {}
        encoded: dict[int, Path] = {}
        failures: list[Exception] = []
        stats_lock = threading.Lock()
        retry_count = 0

        def encode_segment(index: int, workers: int, attempt: int) -> Path:
            if cancel_check():
                raise Cancelled()
            chunk = encoded_dir / f"chunk_{index:05d}.mp4"
            label = labels[index]
            detail = f"Tentativa {attempt}" if attempt > 1 else ""
            if index not in durations:
                durations[index] = self.panel._get_duration_only(segments[index]) or duration_s / len(segments)
            if workers == 1 and attempt > 1:
                threads = _safe_retry_thread_settings(encoder, cpu_count)
                detail += " · threads reduzidas"
            else:
                threads = vc.conversion_thread_settings(encoder, vc.ConversionMode.SEGMENTS, cpu_count,
                                                        logical_cpu_count, workers, overrides=parallel.threads)

            def update_progress(pct: int) -> None:
                with stats_lock:
                    percents[index] = max(0, min(99, pct))
                    overall = sum(percents.values()) // len(segments)
                if progress_callback:
                    progress_callback(10 + int(overall * 0.8))
                else:
                    self.panel._set_status(f"Convertendo trechos ({overall}%)", 10 + int(overall * 0.8))

            def update_speed(speed: float) -> None:
                with stats_lock:
                    speeds[index] = speed
                    combined = sum(speeds.values())
                tracker.live(f"Velocidade real estimada: {combined:.1f}x")

            try:
                self._run_single_ffmpeg(
                    command=vc.parallel_segment_arguments(
                        meta=meta, caps=caps, config=config, input_path=str(segments[index]), output_path=str(chunk),
                        threads=threads, ffmpeg_bin=str(self.panel._ffmpeg()),
                    ),
                    tracker=tracker, task_label=label, duration_s=durations[index], detail=detail,
                    progress_callback=update_progress, speed_callback=update_speed,
                    concurrent_process=True, finalize_task=False,
                )
                if not chunk.is_file() or chunk.stat().st_size <= 0:
                    raise RuntimeError(f"O trecho {index + 1} não produziu uma saída válida.")
                return chunk
            except Exception:
                self._discard_partial(chunk)
                raise
            finally:
                with stats_lock:
                    speeds.pop(index, None)

        def requeue(index: int, error: Exception, old_limit: int, new_limit: int) -> None:
            nonlocal retry_count
            retry_count += 1
            with stats_lock:
                percents[index] = 0
            note = f"{labels[index]} voltou à fila ({_conversion_error_line(error)})."
            if new_limit < old_limit:
                note += f" Processos simultâneos: {old_limit} → {new_limit}."
            tracker.start(labels[index], 0, "na fila para nova tentativa")
            tracker.live(note)
            self.panel._append_log(note)

        def finish(index: int, chunk: Path) -> None:
            with stats_lock:
                percents[index] = 100
            encoded[index] = chunk
            tracker.complete(labels[index])

        def fail(index: int, error: Exception) -> None:
            failures.append(error)
            tracker.fail_task(labels[index], _conversion_error_line(error))

        try:
            worker_limit = run_adaptive_queue(
                range(len(segments)), workers=worker_count, cancel_check=cancel_check, attempt=encode_segment,
                retryable=lambda _, error: (_is_retryable_conversion_failure(error)
                                            or _is_hardware_conversion_failure(error, encoder)),
                on_retry=requeue, on_done=finish, on_failed=fail,
            )
        finally:
            tracker.live("")
        if failures:
            # Não junte trechos de encoders distintos: parâmetros/extradata podem divergir.
            raise _SegmentQueueFailure(failures[0], retry_count, worker_limit, worker_count)

        list_file = parts_dir / "convert_list.txt"
        list_file.write_text(
            "\n".join(f"file '{self.panel._concat_escape(str(encoded[idx].resolve()))}'" for idx in range(len(segments))),
            encoding="utf-8",
        )
        self._run_single_ffmpeg(
            command=vc.parallel_concat_arguments(
                meta=meta, caps=caps, config=config, concat_list_path=str(list_file),
                audio_source_input=str(source),
                output_path=str(staged_output), ffmpeg_bin=str(self.panel._ffmpeg()),
            ),
            tracker=tracker, task_label=concat_label, duration_s=duration_s, detail="",
            progress_callback=(lambda p: progress_callback(90 + int(p * 0.09))) if progress_callback else None,
        )
        output_meta = self._validate_mp4_output(
            staged_output, config, tracker, validate_label=validate_label, meta=meta, parallel=True,
        )
        return {"encoder_used": encoder, "segments": len(segments), "workers": worker_count,
                "worker_limit": worker_limit, "retry_count": retry_count, "output_meta": output_meta}

    def _run_single_ffmpeg(
        self,
        *,
        command: list[str],
        tracker: Any,
        task_label: str,
        duration_s: float,
        detail: str,
        progress_callback=None,
        speed_callback=None,
        concurrent_process: bool = False,
        finalize_task: bool = True,
    ) -> float | None:
        if self.panel.cancel_event.is_set():
            raise Cancelled()
        tracker.start(task_label, 0, detail)
        progress_cmd = [command[0], "-stats_period", "0.1", "-progress", "pipe:1", "-nostats", *command[1:]]
        cmd_index = tracker.command(progress_cmd, probe=False, track_state=True)
        if not progress_callback:
            self.panel._set_status(f"{task_label}...", 0)

        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            process = subprocess.Popen(
                progress_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=flags,
            )
        except OSError:
            tracker.complete_command(cmd_index, False)
            raise
        stderr_lines: deque[str] = deque(maxlen=96)

        def read_stderr() -> None:
            if process.stderr:
                stderr_lines.extend(process.stderr)

        stderr_reader = threading.Thread(target=read_stderr, daemon=True)
        stderr_reader.start()
        last_speed: float | None = None
        succeeded = False
        try:
            if concurrent_process:
                self.panel._register_extra_process(process)
            else:
                with self.panel.process_lock:
                    self.panel.current_process = process
                with self.panel.app.process_lock:
                    self.panel.app.active_processes.add(process)
            fields: dict[str, str] = {}
            while process.poll() is None or (process.stdout and not process.stdout.closed):
                if self.panel.cancel_event.is_set():
                    raise Cancelled()
                line = process.stdout.readline() if process.stdout else ""
                if not line:
                    if process.poll() is not None:
                        break
                    continue
                key, _, value = line.strip().partition("=")
                if key:
                    fields[key] = value
                if key == "progress":
                    sec = self._parse_progress_seconds(fields)
                    speed_str = fields.get("speed", "").strip()
                    speed_val = self._parse_speed(speed_str)
                    if speed_val and speed_val > 0:
                        last_speed = speed_val
                        if speed_callback is not None:
                            speed_callback(speed_val)
                    if duration_s > 0:
                        pct = min(99, int(sec * 100.0 / duration_s))
                        step_detail = " · ".join(p for p in (detail, speed_str) if p)
                        tracker.start(task_label, pct, step_detail)
                        if progress_callback:
                            progress_callback(pct)
                        else:
                            self.panel._set_status(f"{task_label} ({pct}%)", pct)
                    else:
                        media_clock = vc.format_duration_ms(int(sec * 1000.0)) if sec > 0 else ""
                        step_detail = " · ".join(p for p in (detail, media_clock, speed_str) if p)
                        tracker.start(task_label, 0, step_detail)
                        if not progress_callback:
                            self.panel._set_status(f"{task_label} ({media_clock})" if media_clock else f"{task_label}...")
                    fields.clear()
            process.wait()
            stderr_reader.join(timeout=2)
            succeeded = process.returncode == 0 and not self.panel.cancel_event.is_set()
        finally:
            if process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                except OSError:
                    if process.poll() is None:
                        raise
            if concurrent_process:
                self.panel._unregister_extra_process(process)
            else:
                with self.panel.process_lock:
                    self.panel.current_process = None
                with self.panel.app.process_lock:
                    self.panel.app.active_processes.discard(process)
            stderr_reader.join(timeout=2)
            if process.poll() is not None:
                if process.stdout:
                    process.stdout.close()
                if process.stderr:
                    process.stderr.close()
            if isinstance(cmd_index, int) and hasattr(tracker, "complete_command"):
                tracker.complete_command(cmd_index, succeeded)
            else:
                tracker.complete_last_command(succeeded)

        if self.panel.cancel_event.is_set():
            raise Cancelled()
        if not succeeded:
            error = _ConversionProcessError(process.returncode, "".join(stderr_lines))
            if finalize_task:
                tracker.fail_task(task_label, _conversion_error_line(error))
            raise error

        if finalize_task:
            tracker.complete(task_label)
        return last_speed

    def _validate_mp4_output(
        self,
        staged_output: Path,
        config: vc.ConversionConfig,
        tracker: Any,
        *,
        validate_label: str | None = "Validando arquivo MP4",
        meta: vc.VideoMeta | None = None,
        parallel: bool = False,
    ) -> vc.VideoMeta:
        if validate_label:
            tracker.start(validate_label, 0)
        if self.panel.cancel_event.is_set():
            raise Cancelled()
        if not staged_output.is_file() or staged_output.stat().st_size <= 0:
            raise RuntimeError("A conversão não produziu um arquivo válido.")
        vc.validate_faststart(staged_output)
        result = self.probe_video_metadata(staged_output)
        tokens = [t.strip().lower() for t in (result.format_name or "").split(",") if t.strip()]
        if tokens and "mp4" not in tokens:
            raise RuntimeError("A saída não é um vídeo MP4 válido.")
        if (result.duration_ms or 0) <= 0:
            raise RuntimeError("A saída não possui duração válida.")
        if config.audio != vc.AudioMode.NONE and result.audio_index is None:
            raise RuntimeError("A saída não contém a faixa de áudio esperada.")
        copy_video = bool(meta is not None and vc.copies_video(meta, config))
        expected_codec = (meta.video_codec if copy_video else config.codec.stream).strip().lower()
        actual_codec = (result.video_codec or "").strip().lower()
        normalizado_real = vc.normalize_codec(actual_codec)
        normalizado_esperado = vc.normalize_codec(expected_codec)
        mesmo_codec = (
            normalizado_real == normalizado_esperado
            if normalizado_real and normalizado_esperado
            else actual_codec == expected_codec
        )
        if expected_codec and not mesmo_codec:
            raise RuntimeError(
                f"O codec da saída ({actual_codec or 'desconhecido'}) diverge do esperado ({expected_codec})."
            )
        if meta is not None:
            expected_rotation = meta.rotation % 360 if copy_video else 0
            if result.rotation % 360 != expected_rotation:
                detail = (
                    "matriz de rotação residual no paralelo"
                    if parallel and not copy_video
                    else "rotação divergente"
                )
                raise RuntimeError(
                    f"Saída com {detail}: side_data.rotation={result.rotation}, esperado {expected_rotation}."
                )
            expected_size = vc.resolutions(meta)[0] if copy_video else vc.target_resolution(meta, config)
            actual_display = vc.resolutions(result)[0]
            if (actual_display.width, actual_display.height) != (expected_size.width, expected_size.height):
                raise RuntimeError(
                    f"As dimensões exibidas da saída ({actual_display.width}x{actual_display.height}) "
                    f"divergem do esperado ({expected_size.width}x{expected_size.height})."
                )
        if validate_label:
            tracker.complete(validate_label)
        return result

    @staticmethod
    def _parse_progress_seconds(fields: dict[str, str]) -> float:
        raw_us = fields.get("out_time_us") or fields.get("out_time_ms") or ""
        if raw_us and raw_us != "N/A":
            try:
                val = float(raw_us)
                if val >= 0:
                    return val / 1_000_000.0
            except ValueError:
                pass
        raw_time = fields.get("out_time") or ""
        if raw_time:
            ms = vc.parse_ffmpeg_progress_time_ms(f"out_time={raw_time}")
            if ms is not None:
                return ms / 1000.0
        return 0.0

    @staticmethod
    def _parse_speed(speed_str: str) -> float | None:
        match = re.search(r"([0-9]+(?:\.[0-9]+)?)x", speed_str or "")
        if not match:
            return None
        try:
            val = float(match.group(1))
            return val if val > 0 else None
        except ValueError:
            return None

    def _ensure_ui_poll(self, delay_ms: int = UI_QUEUE_POLL_MS) -> None:
        if self._closed or getattr(self, "_ui_poll_after_id", None) is not None:
            return
        try:
            self._ui_poll_after_id = self.root.after(delay_ms, self._poll_ui_queue)
        except Exception:
            self._ui_poll_after_id = None

    def _report_ui_error(self, exc: Exception) -> None:
        report = getattr(self.root, "report_callback_exception", None)
        if report is not None:
            try:
                report(type(exc), exc, exc.__traceback__)
            except Exception:
                pass

    def _poll_ui_queue(self) -> None:
        self._ui_poll_after_id = None
        if self._closed:
            return
        deadline = time.monotonic() + UI_QUEUE_TICK_SECONDS
        # O orçamento só decide se há outro callback neste tick; um callback
        # iniciado sempre termina. Ao estourar, a mensagem seguinte fica para o
        # timer curto, sem preempção ou descarte.
        while not self._closed and time.monotonic() < deadline:
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception as exc:
                self._report_ui_error(exc)
        if self._closed:
            return
        self._ensure_ui_poll(UI_QUEUE_CONTINUE_MS if not self._ui_queue.empty() else UI_QUEUE_POLL_MS)

    def _post_ui(self, callback) -> None:
        """Enfileira para a UI thread; NUNCA chama Tk no worker."""
        if self._closed:
            return
        self._ui_queue.put(callback)

    def _post_ui_progress(self, callback, progress_key) -> None:
        """Substitui só o progresso idempotente mais antigo da MESMA operação."""
        if self._closed:
            return
        pending = getattr(self, "_ui_pending_progress", None)
        lock = getattr(self, "_ui_queue_lock", None)
        if pending is None or lock is None:  # instâncias mínimas de testes antigos
            self._ui_queue.put(callback)
            return
        slot = {"callback": callback, "active": True}
        with lock:
            if self._closed:
                return
            previous = pending.get(progress_key)
            if previous is not None:
                previous["active"] = False
            pending[progress_key] = slot

            def run():
                with lock:
                    if self._closed or not slot["active"]:
                        return
                    slot["active"] = False
                    if pending.get(progress_key) is slot:
                        pending.pop(progress_key, None)
                slot["callback"]()

            self._ui_queue.put(run)

    def shutdown(self) -> None:
        self._closed = True
        self._invalidate_probes()
        self._cancel_keyframe_scan()
        self._release_player()
        pending = getattr(self, "_ui_pending_progress", None)
        lock = getattr(self, "_ui_queue_lock", None)
        if pending is not None and lock is not None:
            with lock:
                for slot in pending.values():
                    slot["active"] = False
                pending.clear()
        # Depois de fechado nenhum callback desta aba pode rodar; soltar também
        # as referências das mensagens que ainda estavam no backlog.
        while True:
            try:
                self._ui_queue.get_nowait()
            except queue.Empty:
                break
        after_id = getattr(self, "_ui_poll_after_id", None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
            self._ui_poll_after_id = None
