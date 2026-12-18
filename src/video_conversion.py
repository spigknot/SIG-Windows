"""Regras puras da ferramenta Converter Videos (sem Tkinter, sem I/O, sem FFmpeg).

Responsabilidade unica: interpretar metadados de video, gerar opcoes dinamicas
de resolucao/FPS/bitrate, aplicar presets amigaveis, selecionar encoders
Windows via video_encoders (GPU prioritaria com fallback CPU), calcular
estimativas de tamanho, validar entradas customizadas, montar os comandos
FFmpeg (fonte unica entre previa e execucao) e formatar estatisticas.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any

from video_encoders import (  # noqa: E402
    ENCODER_ADVANCED_AUTO,
    ENCODER_PATH_CPU,
    ENCODER_PATH_GPU,
    SHORT_JOB_SECONDS,
    EncoderChoice,
    EncoderOption,
    normalize_codec,
    resolve_encoder,
)

MIN_CUSTOM_DIMENSION = 16
MAX_CUSTOM_DIMENSION = 7680
MIN_CUSTOM_FPS = 1
MAX_CUSTOM_FPS = 240
MIN_CUSTOM_VIDEO_KBPS = 1
MAX_CUSTOM_VIDEO_KBPS = 500_000
MIN_CUSTOM_VIDEO_BPS = MIN_CUSTOM_VIDEO_KBPS * 1000
MAX_CUSTOM_VIDEO_BPS = MAX_CUSTOM_VIDEO_KBPS * 1000
MIN_PARALLEL_DURATION_MS = 1_000
_RECOMMENDED_DURATION_PER_SEGMENT_MS = 30_000
MAX_CONVERSION_PROCESSES = 64
MAX_CONVERSION_THREADS = 256
PARALLEL_VIDEO_TIMESCALE = 90_000
# FFmpeg passa -threads para frameNumThreads; x265 exige valor abaixo de 16.
_MAX_X265_FRAME_THREADS = 15

# NVENC falha em dimensoes muito pequenas (medido: 128x128 falha com invalid param).
NVENC_MIN_DIMENSION = 160

_PROGRESS_OUT_TIME_RE = re.compile(r"out_time=([0-9]+:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?)")
_INVALID_FILENAME_CHARS_RE = re.compile(r'[\\/:*?"<>|]')

_STANDARD_EDGES: tuple[int, ...] = (2160, 1440, 1080, 720, 480, 360, 240)
_STANDARD_FPS: tuple[int, ...] = (120, 60, 50, 30, 25, 24, 15)
_HARDWARE_ENCODER_SUFFIXES: tuple[str, ...] = ("_nvenc", "_qsv", "_amf", "_vaapi")


def _round_half_up(value: float) -> int:
    """Arredondamento half-up para valores nao-negativos (alinha com roundToInt/Long)."""
    if value >= 0:
        return int(math.floor(value + 0.5))
    return -int(math.floor(-value + 0.5))


def _clamp_int(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _clamp_float(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


class ConversionMode(Enum):
    SINGLE = "single"
    FILES = "files"
    SEGMENTS = "segments"


@dataclass(frozen=True)
class ThreadSettings:
    """Threads efetivas por processo; None omite a flag do FFmpeg."""

    decoder: int | None = None
    encoder: int | None = None
    filters: int | None = None


@dataclass(frozen=True)
class ThreadOverrides:
    """None usa o padrao SIG, 0 usa o automatico do FFmpeg, >0 e manual."""

    decoder: int | None = None
    encoder: int | None = None
    filters: int | None = None


class Codec(Enum):
    H264 = "h264"
    HEVC = "hevc"

    @property
    def stream(self) -> str:
        return self.value


class AudioMode(Enum):
    COPY = None
    AAC96 = 96_000
    AAC128 = 128_000
    AAC192 = 192_000
    NONE = 0

    @property
    def bps(self) -> int | None:
        return self.value


class Speed(Enum):
    FAST = "fast"
    BALANCED = "balanced"
    SLOW = "slow"


class Preset(Enum):
    CURRENT = "current"
    BALANCED = "balanced"
    SHARE = "share"
    MAXIMUM = "maximum"


class AutoProfile(Enum):
    ORIGINAL = 1.0
    BALANCED = 0.65
    COMPACT = 0.45
    MAXIMUM = 0.28

    @property
    def factor(self) -> float:
        return self.value


@dataclass(frozen=True)
class VideoMeta:
    """Metadados do video de origem. Indices absolutos, taxas em bit/s, SAR antes da rotacao."""

    width: int
    height: int
    video_index: int
    video_codec: str
    audio_index: int | None = None
    audio_codec: str | None = None
    duration_ms: int | None = None
    size_bytes: int | None = None
    video_bps: int | None = None
    audio_bps: int | None = None
    fps: float | None = None
    sar: float = 1.0
    rotation: int = 0
    format_name: str = ""
    total_bps: int | None = None
    audio_rate: int | None = None
    audio_channels: int | None = None
    pix_fmt: str = ""


@dataclass(frozen=True)
class Resolution:
    """Dimensoes de exibicao apos SAR e rotacao. short_edge=None representa o original."""

    short_edge: int | None
    width: int
    height: int


@dataclass(frozen=True)
class EncoderCaps:
    """Encoders reais sondados no Windows (via video_encoders) + disponibilidade de AAC."""

    options: tuple[EncoderOption, ...] = ()
    aac: bool = True
    encoder_path: str = ENCODER_PATH_GPU
    encoder_advanced: str = ENCODER_ADVANCED_AUTO
    short_job_seconds: float = SHORT_JOB_SECONDS

    def resolve_choice(
        self,
        codec: Codec,
        *,
        duration_s: float = 0.0,
        width: int = 0,
        height: int = 0,
    ) -> EncoderChoice | None:
        choice = resolve_encoder(
            codec=codec.stream,
            path=self.encoder_path,
            available=list(self.options),
            advanced=self.encoder_advanced,
            seconds=max(0.0, float(duration_s or 0.0)),
            short_job_seconds=self.short_job_seconds,
        )
        if choice is None:
            return None
        if (
            choice.option.key == "nvenc"
            and width > 0
            and height > 0
            and (width < NVENC_MIN_DIMENSION or height < NVENC_MIN_DIMENSION)
        ):
            fallback = self.fallback_option(codec, primary=choice.option)
            if fallback is not None:
                return EncoderChoice(
                    fallback,
                    f"resolucao {width}x{height} abaixo do minimo suportado pelo NVENC; "
                    f"usando CPU ({fallback.encoder})",
                )
            return None
        return choice

    def encoder_option(
        self,
        codec: Codec,
        *,
        duration_s: float = 0.0,
        width: int = 0,
        height: int = 0,
    ) -> EncoderOption | None:
        choice = self.resolve_choice(codec, duration_s=duration_s, width=width, height=height)
        return choice.option if choice is not None else None

    def encoder(
        self,
        codec: Codec,
        *,
        duration_s: float = 0.0,
        width: int = 0,
        height: int = 0,
    ) -> str | None:
        option = self.encoder_option(codec, duration_s=duration_s, width=width, height=height)
        return option.encoder if option is not None else None

    def fallback_option(self, codec: Codec, *, primary: EncoderOption | None = None) -> EncoderOption | None:
        active = primary or self.encoder_option(codec)
        if active is None or active.path == ENCODER_PATH_CPU:
            return None
        cpu_options = sorted(
            (opt for opt in self.options if opt.codec == codec.stream and opt.path == ENCODER_PATH_CPU),
            key=lambda item: (item.priority, item.encoder),
        )
        for candidate in cpu_options:
            if candidate.encoder != active.encoder:
                return candidate
        return None

    def fallback_encoder(self, codec: Codec, *, duration_s: float = 0.0, width: int = 0, height: int = 0) -> str | None:
        primary = self.encoder_option(codec, duration_s=duration_s, width=width, height=height)
        fallback = self.fallback_option(codec, primary=primary)
        return fallback.encoder if fallback is not None else None

    def with_cpu_fallback(self, codec: Codec) -> "EncoderCaps | None":
        """Devolve novo EncoderCaps forcando CPU para repetir uma tarefa apos falha de GPU."""
        if self.fallback_option(codec) is None:
            return None
        cpu_only = tuple(opt for opt in self.options if opt.path == ENCODER_PATH_CPU)
        return replace(
            self,
            options=cpu_only,
            encoder_path=ENCODER_PATH_CPU,
            encoder_advanced=ENCODER_ADVANCED_AUTO,
        )


def is_hardware_encoder(encoder_name: str | None) -> bool:
    name = (encoder_name or "").strip().lower()
    return bool(name) and name.endswith(_HARDWARE_ENCODER_SUFFIXES)


@dataclass(frozen=True)
class ConversionConfig:
    """Configuracao completa da conversao. None mantem original / automatico."""

    codec: Codec
    short_edge: int | None = None
    fps: int | None = None
    video_bps: int | None = None
    audio: AudioMode = AudioMode.NONE
    speed: Speed = Speed.BALANCED
    auto_profile: AutoProfile = AutoProfile.ORIGINAL
    custom_width: int | None = None
    custom_height: int | None = None
    custom_values: bool = False


@dataclass(frozen=True)
class ParallelConfig:
    """Configuracao do modo paralelo (por trechos/keyframes ou por arquivos em lote)."""

    enabled: bool = False
    requested_segments: int | None = None
    by_files: bool = False
    threads: ThreadOverrides = ThreadOverrides()


@dataclass(frozen=True)
class CustomInputResult:
    """Resultado da validacao dos campos da configuracao personalizada (Custom)."""

    custom_width: int | None
    custom_height: int | None
    fps: int | None
    video_bps: int | None
    width_error: str | None = None
    height_error: str | None = None
    fps_error: str | None = None
    bitrate_error: str | None = None

    @property
    def is_valid(self) -> bool:
        return (
            self.width_error is None
            and self.height_error is None
            and self.fps_error is None
            and self.bitrate_error is None
        )


@dataclass(frozen=True)
class SizeEstimate:
    """Estimativa aproximada antes da conversao; saved_bytes negativo indica crescimento."""

    bytes: int | None
    saved_bytes: int | None
    saved_percent: float | None
    video_bps: int | None = None


@dataclass(frozen=True)
class BatchItemPlan:
    """Plano e estimativa adaptados para um arquivo individual dentro de um lote."""

    meta: VideoMeta
    config: ConversionConfig
    target_resolution: Resolution
    estimate: SizeEstimate
    encoder_name: str | None
    is_copy: bool
    adaptations: tuple[str, ...] = ()


@dataclass(frozen=True)
class BatchEstimate:
    """Estimativa consolidada de um lote de conversao."""

    count: int
    total_duration_ms: int | None
    total_original_bytes: int | None
    total_estimated_bytes: int | None
    saved_bytes: int | None
    saved_percent: float | None
    items: tuple[BatchItemPlan, ...]
    encoders_summary: str


@dataclass(frozen=True)
class PlannedCommand:
    """Um comando FFmpeg planejado (previa ou execucao real)."""

    arguments: list[str]
    repetitions: int = 1
    label: str = ""


# ---------------------------------------------------------------------------
# Metadados e rotacao
# ---------------------------------------------------------------------------

def _parse_positive_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _parse_ratio(text: Any) -> float | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    parts = re.split(r"[/:]", raw, maxsplit=1)
    try:
        numerator = float(parts[0])
        denominator = 1.0 if len(parts) == 1 else float(parts[1])
    except ValueError:
        return None
    if denominator == 0.0:
        return None
    value = numerator / denominator
    return value if math.isfinite(value) and value > 0.0 else None


def normalize_right_angle(degrees: int) -> int:
    """Normaliza angulo multiplo de 90 graus para {0, 90, 180, -90}."""
    normalized = ((int(degrees) % 360) + 360) % 360
    if normalized == 90:
        return 90
    if normalized == 180:
        return 180
    if normalized == 270:
        return -90
    rounded = (((normalized + 45) // 90) * 90) % 360
    if rounded == 90:
        return 90
    if rounded == 180:
        return 180
    if rounded == 270:
        return -90
    return 0


def physical_rotation_filters(counter_clockwise_degrees: int) -> list[str]:
    """Materializa a rotacao de exibicao anti-horaria do FFmpeg nos pixels."""
    angle = normalize_right_angle(counter_clockwise_degrees)
    if angle == -90:
        return ["transpose=1"]
    if angle == 90:
        return ["transpose=2"]
    if angle == 180:
        return ["hflip", "vflip"]
    return []


def validate_faststart(path: Path) -> None:
    """Exige MP4 com faststart: caixa moov antes de mdat no topo do arquivo."""
    arquivo = Path(path)
    try:
        tamanho = arquivo.stat().st_size
    except OSError as exc:
        raise RuntimeError(f"Não foi possível verificar o faststart de '{arquivo.name}': {exc}") from exc
    if tamanho <= 0:
        raise RuntimeError(f"O arquivo '{arquivo.name}' está vazio; faststart indisponível.")
    moov_offset: int | None = None
    mdat_offset: int | None = None
    try:
        with arquivo.open("rb") as fh:
            offset = 0
            while offset < tamanho:
                fh.seek(offset)
                cabecalho = fh.read(8)
                if len(cabecalho) < 8:
                    raise RuntimeError(f"MP4 truncado em '{arquivo.name}': cabeçalho de caixa incompleto.")
                box_size = int.from_bytes(cabecalho[:4], "big")
                box_type = cabecalho[4:8]
                header_size = 8
                if box_size == 1:
                    estendido = fh.read(8)
                    if len(estendido) < 8:
                        raise RuntimeError(f"MP4 truncado em '{arquivo.name}': caixa de 64 bits incompleta.")
                    box_size = int.from_bytes(estendido, "big")
                    header_size = 16
                    if box_size < header_size:
                        raise RuntimeError(f"MP4 inválido em '{arquivo.name}': tamanho de caixa menor que o cabeçalho.")
                elif box_size == 0:
                    box_size = tamanho - offset
                elif box_size < 8:
                    raise RuntimeError(f"MP4 inválido em '{arquivo.name}': tamanho de caixa inválido ({box_size}).")
                if box_size > tamanho - offset:
                    raise RuntimeError(f"MP4 truncado em '{arquivo.name}': caixa {box_type.decode('latin-1', 'replace')} além do fim do arquivo.")
                if box_type == b"moov" and moov_offset is None:
                    moov_offset = offset
                elif box_type == b"mdat" and mdat_offset is None:
                    mdat_offset = offset
                if moov_offset is not None and mdat_offset is not None:
                    break
                offset += box_size
    except RuntimeError:
        raise
    except OSError as exc:
        raise RuntimeError(f"Não foi possível ler '{arquivo.name}' para validar faststart: {exc}") from exc
    if moov_offset is None:
        raise RuntimeError(f"MP4 sem moov atom em '{arquivo.name}': arquivo incompleto ou corrompido.")
    if mdat_offset is None:
        raise RuntimeError(f"MP4 sem mdat em '{arquivo.name}': arquivo incompleto ou sem mídia.")
    if moov_offset > mdat_offset:
        raise RuntimeError(
            f"MP4 sem faststart em '{arquivo.name}': o moov atom está depois do mdat; "
            "o arquivo não inicia a reprodução antes do download completo."
        )


def parse_ffprobe_metadata(data: dict[str, Any], *, fallback_size_bytes: int | None = None) -> VideoMeta:
    """Interpreta o JSON do FFprobe sem confundir capa anexada (attached_pic) com o video."""
    streams = data.get("streams") or []
    video = None
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        if stream.get("codec_type") != "video":
            continue
        disposition = stream.get("disposition") or {}
        try:
            attached = int(disposition.get("attached_pic") or 0)
        except (TypeError, ValueError):
            attached = 0
        if attached == 1:
            continue
        video = stream
        break
    if video is None:
        raise ValueError("O arquivo nao contem uma faixa de video.")

    try:
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
    except (TypeError, ValueError):
        width = height = 0
    if width <= 0 or height <= 0:
        raise ValueError("Nao foi possivel determinar a resolucao do video.")

    audio = next(
        (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"),
        None,
    )
    fmt = data.get("format") or {}

    # side_data_list.rotation segue convencao anti-horaria do FFmpeg;
    # tags.rotate legado e horario (sinal oposto).
    rotation_val: float | None = None
    for side in video.get("side_data_list") or []:
        if isinstance(side, dict) and "rotation" in side and side["rotation"] is not None:
            try:
                rotation_val = float(side["rotation"])
                break
            except (TypeError, ValueError):
                pass
    if rotation_val is None:
        tags = video.get("tags") or {}
        if "rotate" in tags and tags["rotate"] is not None:
            try:
                rotation_val = -float(tags["rotate"])
            except (TypeError, ValueError):
                rotation_val = None
    if rotation_val is None:
        rotation_val = 0.0
    if not math.isfinite(rotation_val) or abs(rotation_val / 90.0 - round(rotation_val / 90.0)) >= 0.001:
        raise ValueError("O video tem uma rotacao nao ortogonal nao suportada.")
    rotation = ((int(round(rotation_val)) % 360) + 360) % 360

    duration_s = _parse_ratio(fmt.get("duration")) or _parse_ratio(video.get("duration"))
    duration_ms = _round_half_up(duration_s * 1000.0) if duration_s is not None else None

    size_bytes = _parse_positive_int(fmt.get("size"))
    if size_bytes is None and fallback_size_bytes is not None and fallback_size_bytes > 0:
        size_bytes = int(fallback_size_bytes)

    fps = _parse_ratio(video.get("avg_frame_rate")) or _parse_ratio(video.get("r_frame_rate"))
    sar = _parse_ratio(video.get("sample_aspect_ratio")) or 1.0

    audio_rate = _parse_positive_int(audio.get("sample_rate")) if audio else None
    audio_channels = _parse_positive_int(audio.get("channels")) if audio else None

    return VideoMeta(
        width=width,
        height=height,
        video_index=int(video.get("index", 0)),
        video_codec=str(video.get("codec_name") or "").strip().lower(),
        audio_index=int(audio["index"]) if audio is not None and "index" in audio else None,
        audio_codec=(str(audio.get("codec_name") or "").strip().lower() or None) if audio is not None else None,
        duration_ms=duration_ms,
        size_bytes=size_bytes,
        video_bps=_parse_positive_int(video.get("bit_rate")),
        audio_bps=_parse_positive_int(audio.get("bit_rate")) if audio is not None else None,
        fps=fps,
        sar=sar,
        rotation=rotation,
        format_name=str(fmt.get("format_name") or "").strip(),
        total_bps=_parse_positive_int(fmt.get("bit_rate")),
        audio_rate=audio_rate,
        audio_channels=audio_channels,
        pix_fmt=str(video.get("pix_fmt") or "").strip().lower(),
    )


def _parse_bitrate_str(text: str | None) -> int | None:
    raw = str(text or "").strip().lower()
    if not raw:
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([km]?)", raw)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2)
    if unit == "m":
        value *= 1_000_000.0
    elif unit == "k":
        value *= 1_000.0
    bps = _round_half_up(value)
    return bps if bps > 0 else None


def meta_from_media_profile(
    media: Any,
    *,
    size_bytes: int | None = None,
    format_name: str = "",
) -> VideoMeta:
    """Fallback quando ffprobe nao esta disponivel: converte MediaProfile do painel FFmpeg."""
    if not getattr(media, "has_video", False):
        raise ValueError("O arquivo nao contem uma faixa de video.")
    width = int(getattr(media, "width", 0) or 0)
    height = int(getattr(media, "height", 0) or 0)
    if width <= 0 or height <= 0:
        raise ValueError("Nao foi possivel determinar a resolucao do video.")
    duration = float(getattr(media, "duration", 0.0) or 0.0)
    duration_ms = _round_half_up(duration * 1000.0) if duration > 0 else None
    fps = _parse_ratio(getattr(media, "fps", ""))
    sar = _parse_ratio(getattr(media, "sar", "")) or 1.0
    rotation = ((int(getattr(media, "rotation", 0) or 0) % 360) + 360) % 360
    has_audio = bool(getattr(media, "has_audio", False))
    video_index = getattr(media, "video_index", None)
    if video_index is None:
        video_index = 0
    audio_index = getattr(media, "audio_index", None) if has_audio else None
    if has_audio and audio_index is None:
        audio_index = 1
    return VideoMeta(
        width=width,
        height=height,
        video_index=video_index,
        video_codec=str(getattr(media, "video_codec", "") or "").strip().lower(),
        audio_index=audio_index,
        audio_codec=(str(getattr(media, "audio_codec", "") or "").strip().lower() or None) if has_audio else None,
        duration_ms=duration_ms,
        size_bytes=size_bytes if (size_bytes and size_bytes > 0) else None,
        video_bps=_parse_bitrate_str(getattr(media, "video_bitrate", "")),
        audio_bps=_parse_bitrate_str(getattr(media, "audio_bitrate", "")) if has_audio else None,
        fps=fps,
        sar=sar,
        rotation=rotation,
        format_name=format_name,
        total_bps=None,
        audio_rate=int(getattr(media, "audio_rate", 0) or 0) or None if has_audio else None,
        audio_channels=int(getattr(media, "audio_channels", 0) or 0) or None if has_audio else None,
        pix_fmt=str(getattr(media, "pix_fmt", "") or "").strip().lower(),
    )


# ---------------------------------------------------------------------------
# Opcoes dinamicas, presets, bitrate e estimativa
# ---------------------------------------------------------------------------

def resolutions(meta: VideoMeta) -> list[Resolution]:
    """Gera as resolucoes de exibicao sem ampliar o raster nem distorcer proporcao."""
    if meta.width <= 0 or meta.height <= 0 or meta.rotation % 90 != 0:
        raise ValueError("Geometria de video nao suportada.")
    sar = meta.sar if (math.isfinite(meta.sar) and meta.sar > 0) else 1.0
    landscape_width = max(1, _round_half_up(meta.width * sar))
    swapped = (meta.rotation % 180) != 0
    width = meta.height if swapped else landscape_width
    height = landscape_width if swapped else meta.height
    short = min(width, height)
    max_w = meta.height if swapped else meta.width
    max_h = meta.width if swapped else meta.height

    items = [Resolution(None, width, height)]
    for edge in _STANDARD_EDGES:
        if edge >= short:
            continue
        w = max(2, _round_half_up(width * edge / short / 2.0) * 2)
        h = max(2, _round_half_up(height * edge / short / 2.0) * 2)
        # Nao aumentar o raster codificado apenas para normalizar pixels anamorficos.
        if w <= max_w and h <= max_h:
            items.append(Resolution(edge, w, h))
    return items


def frame_rates(meta: VideoMeta) -> list[int | None]:
    """None preserva os timestamps originais; apenas FPS estritamente abaixo do original."""
    fps = meta.fps if (meta.fps is not None and math.isfinite(meta.fps) and meta.fps > 0) else 0.0
    return [None] + [rate for rate in _STANDARD_FPS if rate < fps]


def target_resolution(meta: VideoMeta, config: ConversionConfig) -> Resolution:
    if config.custom_width is not None and config.custom_height is not None:
        return Resolution(None, config.custom_width, config.custom_height)
    for item in resolutions(meta):
        if item.short_edge == config.short_edge:
            return item
    raise ValueError("Resolucao indisponivel.")


def codecs(meta: VideoMeta, caps: EncoderCaps) -> list[Codec]:
    duration_s = (meta.duration_ms or 0) / 1000.0
    original = resolutions(meta)[0]
    result: list[Codec] = []
    for codec in Codec:
        if normalize_codec(meta.video_codec) == codec.stream or caps.encoder(
            codec, duration_s=duration_s, width=original.width, height=original.height,
        ) is not None:
            result.append(codec)
    return result


def audio_options(meta: VideoMeta, caps: EncoderCaps) -> list[AudioMode]:
    result: list[AudioMode] = []
    for mode in AudioMode:
        if mode == AudioMode.NONE:
            result.append(mode)
        elif mode == AudioMode.COPY:
            if meta.audio_index is not None and (meta.audio_codec or "").lower() == "aac":
                result.append(mode)
        else:
            if meta.audio_index is not None and caps.aac:
                result.append(mode)
    return result


def default_codec(meta: VideoMeta, caps: EncoderCaps) -> Codec:
    """Mantem H.264 como padrao absoluto; jamais escolhe HEVC automaticamente."""
    duration_s = (meta.duration_ms or 0) / 1000.0
    original = resolutions(meta)[0]
    if caps.encoder(
        Codec.H264, duration_s=duration_s, width=original.width, height=original.height,
    ) is not None:
        return Codec.H264
    norm = normalize_codec(meta.video_codec)
    if norm == Codec.H264.stream:
        return Codec.H264
    if norm == Codec.HEVC.stream:
        return Codec.HEVC
    raise ValueError("Nenhum encoder H.264 compativel com MP4 disponivel.")


def default_audio(meta: VideoMeta, caps: EncoderCaps) -> AudioMode:
    """Preserva o audio original sem recodificar quando AAC; cai para AAC 128 kbps se incompativel."""
    options = audio_options(meta, caps)
    if AudioMode.COPY in options:
        return AudioMode.COPY
    if AudioMode.AAC128 in options:
        return AudioMode.AAC128
    return options[0]


def copies_video(meta: VideoMeta, config: ConversionConfig) -> bool:
    return (
        normalize_codec(meta.video_codec) == config.codec.stream
        and config.short_edge is None
        and config.custom_width is None
        and config.custom_height is None
        and config.fps is None
        and config.video_bps is None
        and config.auto_profile == AutoProfile.ORIGINAL
    )


def _assumed_audio_bps(meta: VideoMeta) -> int:
    if meta.audio_index is None:
        return 0
    if meta.audio_bps is not None and meta.audio_bps > 0:
        return meta.audio_bps
    return 128_000


def reference_bps(meta: VideoMeta) -> int | None:
    """Taxa de video de origem; na falta do stream, desconta 1% de mux e o audio da taxa global."""
    if meta.video_bps is not None and meta.video_bps > 0:
        return meta.video_bps
    total: float | None = None
    if meta.total_bps is not None and meta.total_bps > 0:
        total = float(meta.total_bps)
    elif meta.duration_ms is not None and meta.duration_ms > 0 and meta.size_bytes is not None and meta.size_bytes > 0:
        total = meta.size_bytes * 8000.0 / meta.duration_ms
    if total is None:
        return None
    rate = _round_half_up(total / 1.01 - _assumed_audio_bps(meta))
    return rate if rate > 0 else None


def output_ceiling(meta: VideoMeta, config: ConversionConfig) -> float:
    """Teto coerente com resolucao, FPS e codec de saida."""
    sizes = resolutions(meta)
    original = sizes[0]
    target = target_resolution(meta, config)
    orig_fps = meta.fps if (meta.fps is not None and math.isfinite(meta.fps) and meta.fps > 0) else 30.0
    out_fps = float(config.fps) if config.fps is not None else orig_fps
    density = 0.09 if config.codec == Codec.HEVC else 0.13
    geometry_ceiling = _clamp_float(target.width * target.height * out_fps * density, 64_000.0, 500_000_000.0)
    ref = reference_bps(meta)
    if ref is None:
        return geometry_ceiling
    pixel_ratio = _clamp_float((target.width * target.height) / (original.width * original.height), 0.01, 1.0)
    fps_ratio = _clamp_float(out_fps / orig_fps, 0.05, 1.0)
    codec_ratio = 0.70 if (config.codec == Codec.HEVC and normalize_codec(meta.video_codec) != Codec.HEVC.stream) else 1.0
    scaled_from_source = float(ref) * (pixel_ratio ** 0.85) * (fps_ratio ** 0.75) * codec_ratio
    return max(1.0, min(geometry_ceiling, scaled_from_source))


def auto_video_bps(meta: VideoMeta, config: ConversionConfig) -> int:
    """Bitrate automatico calculado para a combinacao atual de resolucao, FPS, codec e perfil."""
    ceiling = output_ceiling(meta, config)
    ref = reference_bps(meta)
    ceiling_int = max(1, _round_half_up(ceiling))
    max_allowed = min(ceiling_int, ref) if ref is not None else ceiling_int
    floor = min(64_000, max_allowed)
    raw = _clamp_float(ceiling * config.auto_profile.factor, float(floor), float(max_allowed))
    if raw < 10_000.0:
        return _clamp_int(_round_half_up(raw), 1, max_allowed)
    rounded = max(1, _round_half_up(raw / 10_000.0)) * 10_000
    return _clamp_int(rounded, floor, max_allowed)


def effective_video_bps(meta: VideoMeta, config: ConversionConfig) -> int | None:
    if config.video_bps is not None:
        return config.video_bps
    if copies_video(meta, config):
        return reference_bps(meta)
    return auto_video_bps(meta, config)


def bitrates(meta: VideoMeta, config: ConversionConfig) -> list[int | None]:
    """Alvos manuais em ordem decrescente; o primeiro item (None) representa Automatico."""
    ceiling = output_ceiling(meta, config)
    ref = reference_bps(meta)
    ceiling_int = max(1, _round_half_up(ceiling))
    max_allowed = min(ceiling_int, ref) if ref is not None else ceiling_int
    manual: list[int] = []
    for factor in (0.90, 0.65, 0.45, 0.28):
        if ceiling < 10_000.0:
            val = _clamp_int(_round_half_up(ceiling * factor), 1, max_allowed)
        else:
            val = min(max_allowed, max(1, _round_half_up(ceiling * factor / 10_000.0)) * 10_000)
        if val not in manual:
            manual.append(val)
    return [None, *manual]


def build_preset(meta: VideoMeta, caps: EncoderCaps, preset: Preset) -> ConversionConfig:
    """Monta a configuracao completa para um atalho de conversao."""
    codec = default_codec(meta, caps)
    options = audio_options(meta, caps)
    base_audio = default_audio(meta, caps)
    if preset == Preset.MAXIMUM:
        can_keep_compact = AudioMode.COPY in options and (meta.audio_bps is not None and meta.audio_bps <= 96_000)
        audio = base_audio if can_keep_compact else (AudioMode.AAC96 if AudioMode.AAC96 in options else base_audio)
    else:
        audio = base_audio

    copy_only = ConversionConfig(codec=codec, audio=base_audio, auto_profile=AutoProfile.ORIGINAL)
    if preset == Preset.CURRENT:
        return copy_only

    short_map = {Preset.MAXIMUM: 240, Preset.SHARE: 480, Preset.BALANCED: 720}
    fps_map = {Preset.MAXIMUM: 15, Preset.SHARE: 24, Preset.BALANCED: 30}
    profile_map = {
        Preset.MAXIMUM: AutoProfile.MAXIMUM,
        Preset.SHARE: AutoProfile.COMPACT,
        Preset.BALANCED: AutoProfile.BALANCED,
    }
    target_short = short_map[preset]
    max_fps = fps_map[preset]
    auto_profile = profile_map[preset]

    edge = next((r.short_edge for r in resolutions(meta) if min(r.width, r.height) <= target_short), None)
    if (meta.fps or 0.0) <= max_fps:
        fps = None
    else:
        fps = next((f for f in frame_rates(meta) if f is not None and f <= max_fps), None)

    candidate = ConversionConfig(
        codec=codec,
        short_edge=edge,
        fps=fps,
        video_bps=None,
        audio=audio,
        auto_profile=auto_profile,
    )
    duration_s = (meta.duration_ms or 0) / 1000.0
    size = target_resolution(meta, candidate)
    if caps.encoder(codec, duration_s=duration_s, width=size.width, height=size.height) is None:
        return copy_only
    return candidate


def estimate(meta: VideoMeta, config: ConversionConfig, caps: EncoderCaps | None = None) -> SizeEstimate:
    """Estima o tamanho da copia em bytes e a economia antes da conversao."""
    _ = caps  # Nos encoders Windows usamos -maxrate == -b:v, mantendo o tamanho aderente ao alvo.
    video = effective_video_bps(meta, config)
    audio = config.audio.bps if config.audio.bps is not None else _assumed_audio_bps(meta)
    estimated_bytes: int | None = None
    if meta.duration_ms is not None and meta.duration_ms > 0 and video is not None:
        estimated_bytes = _round_half_up((video + audio) * meta.duration_ms / 8000.0 * 1.01)
    original = meta.size_bytes if (meta.size_bytes is not None and meta.size_bytes > 0) else None
    saved = (original - estimated_bytes) if (original is not None and estimated_bytes is not None) else None
    saved_pct = (100.0 * saved / original) if (saved is not None and original is not None) else None
    return SizeEstimate(bytes=estimated_bytes, saved_bytes=saved, saved_percent=saved_pct, video_bps=video)


# ---------------------------------------------------------------------------
# Validacao Custom
# ---------------------------------------------------------------------------

def parse_custom_inputs(
    width_text: str,
    height_text: str,
    fps_text: str,
    bitrate_kbps_text: str,
) -> CustomInputResult:
    w_trim = (width_text or "").strip()
    h_trim = (height_text or "").strip()
    fps_trim = (fps_text or "").strip()
    rate_trim = (bitrate_kbps_text or "").strip()

    w_out: int | None = None
    h_out: int | None = None
    w_err: str | None = None
    h_err: str | None = None
    if w_trim or h_trim:
        if not w_trim:
            w_err = "Informe a largura."
        if not h_trim:
            h_err = "Informe a altura."
        if w_trim:
            try:
                w = int(w_trim)
            except ValueError:
                w = None
            if w is None or not (MIN_CUSTOM_DIMENSION <= w <= MAX_CUSTOM_DIMENSION):
                w_err = f"Informe um valor entre {MIN_CUSTOM_DIMENSION} e {MAX_CUSTOM_DIMENSION}."
            elif w % 2 != 0:
                w_err = f"Use um numero par (ex.: {w - 1} ou {w + 1})."
            else:
                w_out = w
        if h_trim:
            try:
                h = int(h_trim)
            except ValueError:
                h = None
            if h is None or not (MIN_CUSTOM_DIMENSION <= h <= MAX_CUSTOM_DIMENSION):
                h_err = f"Informe um valor entre {MIN_CUSTOM_DIMENSION} e {MAX_CUSTOM_DIMENSION}."
            elif h % 2 != 0:
                h_err = f"Use um numero par (ex.: {h - 1} ou {h + 1})."
            else:
                h_out = h

    fps_out: int | None = None
    fps_err: str | None = None
    if fps_trim:
        try:
            f = int(fps_trim)
        except ValueError:
            f = None
        if f is None or not (MIN_CUSTOM_FPS <= f <= MAX_CUSTOM_FPS):
            fps_err = f"Informe um valor entre {MIN_CUSTOM_FPS} e {MAX_CUSTOM_FPS}."
        else:
            fps_out = f

    bps_out: int | None = None
    rate_err: str | None = None
    if rate_trim:
        try:
            k = int(rate_trim)
        except ValueError:
            k = None
        if k is None or not (MIN_CUSTOM_VIDEO_KBPS <= k <= MAX_CUSTOM_VIDEO_KBPS):
            rate_err = f"Informe um valor entre {MIN_CUSTOM_VIDEO_KBPS} e {MAX_CUSTOM_VIDEO_KBPS} kbps."
        else:
            bps_out = k * 1000

    return CustomInputResult(w_out, h_out, fps_out, bps_out, w_err, h_err, fps_err, rate_err)


# ---------------------------------------------------------------------------
# Perfis de execucao, paralelismo e keyframes
# ---------------------------------------------------------------------------

def _parse_nonnegative_count(value: Any, maximum: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        count = int(value)
    except ValueError:
        return None
    return min(count, maximum) if count >= 0 else None


def _parallel_encoder_family(encoder: str | None, hardware_encoder: bool) -> str:
    if encoder is None:
        return "nvenc" if hardware_encoder else "cpu"
    if encoder.strip().lower().endswith("_nvenc"):
        return "nvenc"
    return "other_gpu" if is_hardware_encoder(encoder) else "cpu"


def default_parallel_segments(
    cpu_count: int, *, hardware_encoder: bool = False, encoder: str | None = None,
) -> int:
    safe_cpu = max(1, int(cpu_count or 1))
    family = _parallel_encoder_family(encoder, hardware_encoder)
    if family == "nvenc":
        # Ganho semelhante em 4 e 10 no benchmark; 4 evita o custo de RAM de 10.
        return min(4, safe_cpu)
    if family == "other_gpu":
        return min(2, safe_cpu)
    return _clamp_int(safe_cpu - 1, 1, 6)


def resolve_target_segments(
    parallel: ParallelConfig,
    cpu_count: int,
    *,
    hardware_encoder: bool = False,
    encoder: str | None = None,
) -> int:
    requested = _parse_nonnegative_count(parallel.requested_segments, MAX_CONVERSION_PROCESSES)
    return requested or default_parallel_segments(cpu_count, hardware_encoder=hardware_encoder, encoder=encoder)


def _conversion_encoder(meta: VideoMeta, caps: EncoderCaps, config: ConversionConfig, size: Resolution) -> str | None:
    return caps.encoder(config.codec, duration_s=(meta.duration_ms or 0) / 1000.0, width=size.width, height=size.height)


def _eligible_segment_encoder(meta: VideoMeta, caps: EncoderCaps, config: ConversionConfig) -> str | None:
    if copies_video(meta, config) or (meta.duration_ms or 0) < MIN_PARALLEL_DURATION_MS:
        return None
    try:
        size = target_resolution(meta, config)
    except ValueError:
        return None
    return _conversion_encoder(meta, caps, config, size)


def is_parallel_eligible(meta: VideoMeta, caps: EncoderCaps, config: ConversionConfig) -> bool:
    return _eligible_segment_encoder(meta, caps, config) is not None


def can_use_parallel(
    meta: VideoMeta,
    caps: EncoderCaps,
    config: ConversionConfig,
    parallel: ParallelConfig,
    cpu_count: int,
) -> bool:
    encoder = _eligible_segment_encoder(meta, caps, config) if parallel.enabled else None
    return encoder is not None and resolve_target_segments(parallel, cpu_count, encoder=encoder) >= 2


def recommended_single_parallel(meta: VideoMeta, caps: EncoderCaps, config: ConversionConfig, cpu_count: int) -> bool:
    """Recomenda trechos apenas se o padrao deixar ao menos 30 s por trecho."""
    encoder = _eligible_segment_encoder(meta, caps, config)
    if encoder is None:
        return False
    count = default_parallel_segments(cpu_count, encoder=encoder)
    return count >= 2 and (meta.duration_ms or 0) >= count * _RECOMMENDED_DURATION_PER_SEGMENT_MS


def default_parallel_files(
    cpu_count: int, *, hardware_encoder: bool = False, encoder: str | None = None,
) -> int:
    safe_cpu = max(1, int(cpu_count or 1))
    if _parallel_encoder_family(encoder, hardware_encoder) == "nvenc":
        # O default conserva RAM/sessoes e escala em 12c -> 4, 18c -> 5.
        return _clamp_int(max(min(2, safe_cpu), safe_cpu // 3), 1, 5)
    # CPU x264 n=2 foi a melhor celula da grade de threads; AMF/QSV nao foram medidos.
    return min(2, safe_cpu)


def resolve_parallel_file_workers(
    parallel: ParallelConfig,
    cpu_count: int,
    file_count: int,
    *,
    hardware_encoder: bool = False,
    encoder: str | None = None,
) -> int:
    """Resolve quantos arquivos serao convertidos simultaneamente no modo lote."""
    safe_files = int(file_count or 0)
    if not parallel.enabled or not parallel.by_files or safe_files < 2:
        return 1
    requested = _parse_nonnegative_count(parallel.requested_segments, MAX_CONVERSION_PROCESSES)
    target = requested or default_parallel_files(cpu_count, hardware_encoder=hardware_encoder, encoder=encoder)
    return min(target, safe_files)


def _default_thread_settings(
    encoder: str, mode: ConversionMode, cores: int, logical: int, count: int,
) -> ThreadSettings:
    if mode == ConversionMode.SINGLE or count == 1:
        return ThreadSettings()

    per_worker = max(1, cores // count)
    if encoder.endswith("_nvenc"):
        if count >= 10:
            # Fase 3: filas de decode maiores ajudaram no Xeon 18c/36t.
            cap, divisor = (12, 3) if mode == ConversionMode.FILES else (8, 4)
            return ThreadSettings(min(cap, max(1, logical // divisor)), None, 1)
        if mode == ConversionMode.FILES and count == 5 and cores >= 16:
            return ThreadSettings()  # Fase 3: auto/auto superou 12/1 em n=5.
        return ThreadSettings(min(8, per_worker), None, min(4, per_worker))

    if is_hardware_encoder(encoder):
        return ThreadSettings(min(4, per_worker), None, min(2, per_worker))
    if encoder == "libx264":
        if mode == ConversionMode.SEGMENTS:
            budget = _clamp_int(logical // count, 1, 16)
            return ThreadSettings(budget, budget, 1)
        if count == 2:
            budget = _clamp_int(logical // count, 1, 18)
            return ThreadSettings(budget, budget)
        budget = min(18, per_worker)
    else:
        # Outros encoders CPU, incluindo x265: nao herdam a grade do x264.
        budget = min(8, per_worker)
    return ThreadSettings(budget, budget, min(2, budget))


def _parse_thread_override(value: Any) -> int | None:
    return _parse_nonnegative_count(value, MAX_CONVERSION_THREADS)


def _with_thread_override(value: int | None, default: int | None) -> int | None:
    count = _parse_thread_override(value)
    return default if count is None else count or None


def _output_thread_count(encoder: str, count: int | None) -> int | None:
    if count is None or count <= 0 or is_hardware_encoder(encoder):
        return None
    cap = _MAX_X265_FRAME_THREADS if encoder.strip().lower() == "libx265" else MAX_CONVERSION_THREADS
    return min(cap, count)


def conversion_thread_settings(
    encoder: str | None,
    mode: ConversionMode,
    cpu_count: int,
    logical_cpu_count: int,
    workers: int,
    *,
    overrides: ThreadOverrides | None = None,
) -> ThreadSettings:
    """Resolve threads por processo usando a concorrencia real de conversao."""
    name = (encoder or "").strip().lower()
    if not name or name == "copy":
        return ThreadSettings()
    cores = max(1, int(cpu_count or 1))
    logical = max(cores, int(logical_cpu_count or cores))
    count = max(1, int(workers or 1))
    defaults = _default_thread_settings(name, mode, cores, logical, count)
    if overrides is None:
        return defaults
    return ThreadSettings(
        decoder=_with_thread_override(overrides.decoder, defaults.decoder),
        encoder=_output_thread_count(name, _with_thread_override(overrides.encoder, defaults.encoder)),
        filters=_with_thread_override(overrides.filters, defaults.filters),
    )


def parallel_worker_threads(encoder: str, cpu_count: int, worker_count: int) -> int:
    # Benchmark (18 nucleos): GPU arquivos n=10 threads_in 12->1.83x,
    # 18->1.80x, 2->1.65x, 1->1.23x; GPU trechos n=10 threads 8->1.14x.
    # Piso 4 na GPU evita estrangular o decoder; teto 12 cobre o otimo.
    # CPU 1 arquivo: threads 36->1.12x vs auto->1.00x; teto 18 libera o
    # ganho sem oversubscription descontrolado em n>=2.
    safe_cpu = max(1, int(cpu_count or 1))
    safe_workers = max(1, int(worker_count or 1))
    per_worker = safe_cpu // safe_workers
    if is_hardware_encoder(encoder):
        return _clamp_int(per_worker, min(4, safe_cpu), 12)
    return _clamp_int(per_worker, 1, 18)


def parallel_filter_threads(encoder: str, cpu_count: int, worker_count: int) -> int:
    worker_threads = parallel_worker_threads(encoder, cpu_count, worker_count)
    cap = 4 if is_hardware_encoder(encoder) else 2
    return _clamp_int(worker_threads, 1, cap)


def select_keyframe_split_points(
    keyframes_ms: list[int],
    duration_ms: int,
    target_segments: int,
) -> list[float]:
    """Seleciona ate target_segments - 1 keyframes (em segundos) mais proximos da divisao uniforme."""
    if target_segments <= 1 or duration_ms <= 200:
        return []
    usable = sorted({int(k) for k in keyframes_ms if 100 < int(k) < duration_ms - 100})
    if not usable:
        return []
    if len(usable) <= target_segments - 1:
        return [k / 1000.0 for k in usable]
    segment_ms = duration_ms / float(target_segments)
    used: set[int] = set()
    selected: list[int] = []
    for i in range(1, target_segments):
        target = segment_ms * i
        best = min((k for k in usable if k not in used), key=lambda k: abs(k - target), default=None)
        if best is not None:
            used.add(best)
            selected.append(best)
    return [k / 1000.0 for k in sorted(selected)]


def parse_ffmpeg_progress_time_ms(text: str) -> int | None:
    """Interpreta out_time=HH:MM:SS.mmm emitido por -progress pipe:1."""
    matches = list(_PROGRESS_OUT_TIME_RE.finditer(text or ""))
    if not matches:
        return None
    raw = matches[-1].group(1)
    parts = raw.split(":")
    if len(parts) != 3:
        return None
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
        sec_parts = parts[2].split(".", 1)
        seconds = int(sec_parts[0])
        millis = int(sec_parts[1][:3].ljust(3, "0")) if len(sec_parts) > 1 and sec_parts[1] else 0
    except ValueError:
        return None
    return (((hours * 60 + minutes) * 60 + seconds) * 1000) + millis


# ---------------------------------------------------------------------------
# Validacao e geracao de comandos FFmpeg (fonte unica de verdade)
# ---------------------------------------------------------------------------

def _validate_and_resolve_size(meta: VideoMeta, config: ConversionConfig) -> Resolution:
    has_custom_size = config.custom_width is not None or config.custom_height is not None
    if has_custom_size:
        cw = config.custom_width
        ch = config.custom_height
        if (
            cw is None
            or ch is None
            or not (MIN_CUSTOM_DIMENSION <= cw <= MAX_CUSTOM_DIMENSION)
            or cw % 2 != 0
            or not (MIN_CUSTOM_DIMENSION <= ch <= MAX_CUSTOM_DIMENSION)
            or ch % 2 != 0
        ):
            raise ValueError("Resolucao customizada invalida.")
        size = Resolution(None, cw, ch)
    else:
        size = target_resolution(meta, config)

    if config.custom_values:
        if config.fps is not None and not (MIN_CUSTOM_FPS <= config.fps <= MAX_CUSTOM_FPS):
            raise ValueError("FPS invalido.")
        if config.video_bps is not None and not (MIN_CUSTOM_VIDEO_BPS <= config.video_bps <= MAX_CUSTOM_VIDEO_BPS):
            raise ValueError("Bitrate de video invalido.")
    else:
        if config.fps not in frame_rates(meta):
            raise ValueError("FPS acima da origem ou indisponivel.")
        ref = reference_bps(meta)
        if config.video_bps is not None and (config.video_bps <= 0 or (ref is not None and config.video_bps > ref)):
            raise ValueError("O alvo de bitrate deve ser positivo e nao superar o original.")
    return size


def encoder_supports_speed(encoder_name: str | None) -> bool:
    enc = (encoder_name or "").strip().lower()
    return enc in (
        "libx264",
        "libx265",
        "h264_nvenc",
        "hevc_nvenc",
        "h264_qsv",
        "hevc_qsv",
        "h264_amf",
        "hevc_amf",
    )


def video_encoder_arguments(encoder: str, rate_bps: int, speed: Speed) -> list[str]:
    """Monta os argumentos de codificacao de video coerentes com cada encoder Windows."""
    enc = (encoder or "").strip().lower()
    rate = str(max(1, int(rate_bps)))
    bufsize = str(max(2, int(rate_bps) * 2))

    if enc in ("libx264", "libx265"):
        preset = {Speed.FAST: "fast", Speed.BALANCED: "medium", Speed.SLOW: "slow"}[speed]
        return ["-c:v", enc, "-b:v", rate, "-pix_fmt", "yuv420p", "-preset", preset]
    if enc in ("h264_nvenc", "hevc_nvenc"):
        preset = {Speed.FAST: "p2", Speed.BALANCED: "p4", Speed.SLOW: "p6"}[speed]
        return [
            "-c:v", enc,
            "-preset", preset,
            "-rc", "vbr",
            "-b:v", rate,
            "-maxrate", rate,
            "-bufsize", bufsize,
            "-pix_fmt", "yuv420p",
        ]
    if enc in ("h264_qsv", "hevc_qsv"):
        preset = {Speed.FAST: "veryfast", Speed.BALANCED: "medium", Speed.SLOW: "slow"}[speed]
        return [
            "-c:v", enc,
            "-preset", preset,
            "-b:v", rate,
            "-maxrate", rate,
            "-bufsize", bufsize,
            "-pix_fmt", "nv12",
        ]
    if enc in ("h264_amf", "hevc_amf"):
        quality = {Speed.FAST: "speed", Speed.BALANCED: "balanced", Speed.SLOW: "quality"}[speed]
        return [
            "-c:v", enc,
            "-quality", quality,
            "-rc", "vbr_peak",
            "-b:v", rate,
            "-maxrate", rate,
            "-bufsize", bufsize,
            "-pix_fmt", "yuv420p",
        ]
    return ["-c:v", enc, "-b:v", rate, "-pix_fmt", "yuv420p"]


def _thread_input_arguments(threads: ThreadSettings) -> list[str]:
    args: list[str] = []
    if decoder := _parse_thread_override(threads.decoder):
        args += ["-threads", str(decoder)]
    if filters := _parse_thread_override(threads.filters):
        args += ["-filter_threads", str(filters)]
    return args


def _thread_output_arguments(encoder: str, threads: ThreadSettings, *, legacy: bool) -> list[str]:
    count = _output_thread_count(encoder, _parse_thread_override(threads.encoder))
    if count is None:
        return []
    return ["-threads" if legacy else "-threads:v", str(count)]


def _legacy_thread_settings(worker_threads: int | None, filter_threads: int | None) -> ThreadSettings:
    count = max(1, int(worker_threads)) if worker_threads is not None else None
    filters = max(1, int(filter_threads)) if filter_threads is not None else None
    return ThreadSettings(count, count, filters)


def conversion_arguments(
    meta: VideoMeta,
    caps: EncoderCaps,
    config: ConversionConfig,
    input_path: str,
    output_path: str,
    *,
    ffmpeg_bin: str = "ffmpeg",
    overwrite: bool = True,
    worker_threads: int | None = None,
    filter_threads: int | None = None,
    threads: ThreadSettings | None = None,
) -> list[str]:
    """Argumentos completos para conversao direta (fonte unica entre previa e execucao)."""
    if not str(input_path).strip() or not str(output_path).strip() or str(input_path) == str(output_path):
        raise ValueError("A saida deve ser diferente da entrada.")
    if meta.video_index < 0 or (meta.audio_index is not None and (meta.audio_index < 0 or meta.audio_index == meta.video_index)):
        raise ValueError("Indices de stream invalidos.")
    if config.audio not in audio_options(meta, caps):
        raise ValueError("Modo de audio indisponivel.")

    has_custom_size = config.custom_width is not None or config.custom_height is not None
    size = _validate_and_resolve_size(meta, config)
    copy_video = copies_video(meta, config)
    settings = ThreadSettings() if copy_video else (threads or _legacy_thread_settings(worker_threads, filter_threads))

    args: list[str] = [
        str(ffmpeg_bin),
        "-hide_banner",
        "-nostdin",
        "-y" if overwrite else "-n",
    ]
    args += _thread_input_arguments(settings)
    args += [
        "-i",
        str(input_path),
        "-map",
        f"0:{meta.video_index}",
    ]
    if config.audio != AudioMode.NONE:
        args += ["-map", f"0:{meta.audio_index}"]

    if copy_video:
        args += ["-c:v", "copy"]
    else:
        encoder = _conversion_encoder(meta, caps, config, size)
        if not encoder:
            raise ValueError("Recodificacao indisponivel para este codec.")
        rate = effective_video_bps(meta, config)
        if rate is None:
            raise ValueError("Bitrate de video indisponivel.")
        args += video_encoder_arguments(encoder, rate, config.speed)
        args += _thread_output_arguments(encoder, settings, legacy=threads is None)

        # O FFmpeg aplica a matriz de rotacao antes de -vf; nao girar uma segunda vez.
        filters: list[str] = []
        if config.short_edge is not None or has_custom_size:
            filters.append(f"scale={size.width}:{size.height}")
            filters.append("setsar=1")
        elif meta.width % 2 != 0 or meta.height % 2 != 0:
            filters.append("scale=max(2\\,trunc(iw/2)*2):max(2\\,trunc(ih/2)*2)")
        if config.fps is not None:
            filters.append(f"fps={config.fps}")
        if filters:
            args += ["-vf", ",".join(filters)]
        if config.fps is None:
            args += ["-fps_mode", "passthrough", "-enc_time_base", "-1"]

    if config.codec == Codec.HEVC:
        args += ["-tag:v", "hvc1"]

    if config.audio == AudioMode.NONE:
        args.append("-an")
    elif config.audio == AudioMode.COPY:
        args += ["-c:a", "copy"]
    else:
        args += ["-c:a", "aac", "-b:a", str(config.audio.bps)]

    args += ["-map_chapters", "0", "-movflags", "+faststart", "-f", "mp4", str(output_path)]
    return args


def parallel_split_arguments(
    meta: VideoMeta,
    input_path: str,
    output_pattern: str,
    split_points_sec: list[float],
    target_segments: int,
    *,
    ffmpeg_bin: str = "ffmpeg",
) -> list[str]:
    """Etapa 1 do modo paralelo: divide apenas a faixa de video nos keyframes sem recodificar."""
    if not str(input_path).strip() or not str(output_pattern).strip():
        raise ValueError("Entrada e padrao de saida sao obrigatorios.")
    if meta.video_index < 0:
        raise ValueError("Indice de video invalido.")
    duration_s = max(1_000, meta.duration_ms or 1_000) / 1000.0
    safe_targets = max(1, int(target_segments))
    args: list[str] = [
        str(ffmpeg_bin),
        "-hide_banner",
        "-nostdin",
        "-y",
        "-noautorotate",
        f"-display_rotation:{meta.video_index}",
        "0",
        "-i",
        str(input_path),
        "-map",
        f"0:{meta.video_index}",
        "-an",
        "-sn",
        "-dn",
        "-c:v",
        "copy",
        "-f",
        "segment",
    ]
    if split_points_sec:
        times = ",".join(f"{pt:.3f}" for pt in sorted(split_points_sec))
        args += ["-segment_times", times]
    else:
        seg_time = max(1.0, duration_s / float(safe_targets))
        args += ["-segment_time", f"{seg_time:.1f}"]
    args += [
        "-reset_timestamps", "1",
        "-segment_format", "matroska",
        "-avoid_negative_ts", "make_zero",
        str(output_pattern),
    ]
    return args


def parallel_segment_arguments(
    meta: VideoMeta,
    caps: EncoderCaps,
    config: ConversionConfig,
    input_path: str,
    output_path: str,
    *,
    worker_threads: int = 1,
    filter_threads: int | None = None,
    ffmpeg_bin: str = "ffmpeg",
    threads: ThreadSettings | None = None,
) -> list[str]:
    """Etapa 2 do modo paralelo: recodifica um trecho MKV de video para MP4 intermediario."""
    if not str(input_path).strip() or not str(output_path).strip() or str(input_path) == str(output_path):
        raise ValueError("A saida deve ser diferente da entrada.")
    if copies_video(meta, config):
        raise ValueError("Copia direta de video nao usa conversao paralela.")
    has_custom_size = config.custom_width is not None or config.custom_height is not None
    size = _validate_and_resolve_size(meta, config)
    encoder = _conversion_encoder(meta, caps, config, size)
    if not encoder:
        raise ValueError("Recodificacao indisponivel para este codec.")
    rate = effective_video_bps(meta, config)
    if rate is None:
        raise ValueError("Bitrate de video indisponivel.")
    settings = threads
    if settings is None:
        settings = _legacy_thread_settings(worker_threads, filter_threads)
        if settings.filters is None:
            cap = 4 if is_hardware_encoder(encoder) else 2
            settings = replace(settings, filters=min(cap, settings.decoder or 1))

    args: list[str] = [
        str(ffmpeg_bin),
        "-hide_banner",
        "-nostdin",
        "-y",
    ]
    args += _thread_input_arguments(settings)
    args += [
        "-noautorotate",
        "-display_rotation:v:0", "0",
        "-i", str(input_path),
        "-map", "0:v:0",
        "-an", "-sn", "-dn",
    ]
    args += video_encoder_arguments(encoder, rate, config.speed)
    args += _thread_output_arguments(encoder, settings, legacy=threads is None)

    filters: list[str] = []
    # Os trechos MKV foram cortados sem autorotacao; materializamos a rotacao original antes de scale/fps.
    filters.extend(physical_rotation_filters(meta.rotation))
    if config.short_edge is not None or has_custom_size:
        filters.append(f"scale={size.width}:{size.height}")
        filters.append("setsar=1")
    elif meta.width % 2 != 0 or meta.height % 2 != 0:
        filters.append("scale=max(2\\,trunc(iw/2)*2):max(2\\,trunc(ih/2)*2)")
    if config.fps is not None:
        filters.append(f"fps={config.fps}")
    if filters:
        args += ["-vf", ",".join(filters)]
    if config.fps is None:
        args += ["-fps_mode", "passthrough", "-enc_time_base", "-1"]
    if config.codec == Codec.HEVC:
        args += ["-tag:v", "hvc1"]
    args += [
        "-video_track_timescale", str(PARALLEL_VIDEO_TIMESCALE),
        "-avoid_negative_ts", "make_zero",
        "-map_chapters", "-1",
        "-f", "mp4",
        str(output_path),
    ]
    return args


def parallel_concat_arguments(
    meta: VideoMeta,
    caps: EncoderCaps,
    config: ConversionConfig,
    concat_list_path: str,
    audio_source_input: str,
    output_path: str,
    *,
    ffmpeg_bin: str = "ffmpeg",
) -> list[str]:
    """Etapa 3: concatena vídeo e restaura tags, capítulos e áudio opcional da origem."""
    if not str(concat_list_path).strip() or not str(output_path).strip():
        raise ValueError("Lista de trechos e saida sao obrigatorias.")
    if config.audio not in audio_options(meta, caps):
        raise ValueError("Modo de audio indisponivel.")
    include_audio = config.audio != AudioMode.NONE
    if not str(audio_source_input or "").strip():
        raise ValueError("Origem necessária para preservar metadados e capítulos.")
    if include_audio and meta.audio_index is None:
        raise ValueError("Fonte de audio indisponivel para a juncao final.")

    args: list[str] = [
        str(ffmpeg_bin),
        "-hide_banner",
        "-nostdin",
        "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", str(concat_list_path),
    ]
    # O manifesto não carrega os metadados da mídia original.
    args += ["-i", str(audio_source_input), "-map", "0:v:0"]
    if include_audio:
        args += ["-map", f"1:{meta.audio_index}"]
    args += ["-c:v", "copy"]
    if config.codec == Codec.HEVC:
        args += ["-tag:v", "hvc1"]
    if config.audio == AudioMode.NONE:
        args.append("-an")
    elif config.audio == AudioMode.COPY:
        args += ["-c:a", "copy"]
    else:
        args += ["-c:a", "aac", "-b:a", str(config.audio.bps)]
    args += [
        "-video_track_timescale", str(PARALLEL_VIDEO_TIMESCALE),
        "-avoid_negative_ts", "make_zero",
        "-map_metadata", "1", "-map_chapters", "1",
        "-movflags", "+faststart",
        "-f", "mp4",
        str(output_path),
    ]
    return args


def plan_commands(
    meta: VideoMeta,
    caps: EncoderCaps,
    config: ConversionConfig,
    *,
    input_path: str,
    output_path: str,
    parallel: ParallelConfig,
    cpu_count: int,
    logical_cpu_count: int | None = None,
    keyframes_ms: list[int] | None = None,
    keyframes_scanned: bool = False,
    ffmpeg_bin: str = "ffmpeg",
) -> list[PlannedCommand]:
    """Planeja os comandos de um video; sem contagem logica explicita, usa a fisica."""
    logical = cpu_count if logical_cpu_count is None else logical_cpu_count
    segment_encoder = None
    if parallel.enabled and not parallel.by_files:
        segment_encoder = _eligible_segment_encoder(meta, caps, config)
    target_count = resolve_target_segments(parallel, cpu_count, encoder=segment_encoder) if segment_encoder else 1
    if target_count >= 2:
        split_points = select_keyframe_split_points(keyframes_ms or [], meta.duration_ms or 0, target_count)
        if split_points or not keyframes_scanned:
            segment_count = len(split_points) + 1 if split_points else target_count
            threads = conversion_thread_settings(
                segment_encoder, ConversionMode.SEGMENTS, cpu_count, logical, segment_count, overrides=parallel.threads,
            )
            split_args = parallel_split_arguments(
                meta=meta,
                input_path=input_path,
                output_pattern="part_%05d.mkv",
                split_points_sec=split_points,
                target_segments=target_count,
                ffmpeg_bin=ffmpeg_bin,
            )
            seg_args = parallel_segment_arguments(
                meta=meta,
                caps=caps,
                config=config,
                input_path="part_00000.mkv",
                output_path="chunk_00000.mp4",
                ffmpeg_bin=ffmpeg_bin,
                threads=threads,
            )
            concat_args = parallel_concat_arguments(
                meta=meta,
                caps=caps,
                config=config,
                concat_list_path="convert_list.txt",
                audio_source_input=input_path,
                output_path=output_path,
                ffmpeg_bin=ffmpeg_bin,
            )
            return [
                PlannedCommand(split_args, repetitions=1, label="Dividindo video em trechos"),
                PlannedCommand(seg_args, repetitions=segment_count, label="Convertendo trechos em paralelo"),
                PlannedCommand(concat_args, repetitions=1, label="Juntando video final"),
            ]

    copy_video = copies_video(meta, config)
    encoder = None if copy_video else _conversion_encoder(meta, caps, config, target_resolution(meta, config))
    threads = conversion_thread_settings(
        encoder, ConversionMode.SINGLE, cpu_count, logical, 1, overrides=parallel.threads,
    )
    seq_args = conversion_arguments(
        meta,
        caps,
        config,
        input_path,
        output_path,
        ffmpeg_bin=ffmpeg_bin,
        threads=threads,
    )
    label = "Copiando video sem recodificar" if copy_video else "Convertendo video"
    return [PlannedCommand(seq_args, repetitions=1, label=label)]


# ---------------------------------------------------------------------------
# Formatacao amigavel (UI, detalhes, estimativa e estatisticas)
# ---------------------------------------------------------------------------

def build_output_stem(source_name: str) -> str:
    stem = Path(source_name).stem.strip() if source_name else ""
    base = _INVALID_FILENAME_CHARS_RE.sub("_", stem or "video")[:90]
    return f"{base}_convertido"


def format_decimal(value: float) -> str:
    text = f"{value:.2f}".replace(".", ",").rstrip("0").rstrip(",")
    return text or "0"


def format_bytes(size: int | None) -> str:
    if size is None:
        return "indisponível"
    if size >= 1_000_000_000:
        return f"{format_decimal(size / 1e9)} GB"
    if size >= 1_000_000:
        return f"{format_decimal(size / 1e6)} MB"
    return f"{format_decimal(size / 1000.0)} kB"


def format_bitrate(bps: int | None) -> str:
    if bps is None or bps <= 0:
        return "bitrate indisponível"
    if bps >= 1_000_000:
        return f"{format_decimal(bps / 1e6)} Mbps"
    return f"{format_decimal(bps / 1000.0)} kbps"


def format_duration_ms(ms: int) -> str:
    safe_ms = max(0, int(ms))
    total_seconds = safe_ms // 1000
    millis = safe_ms % 1000
    seconds = total_seconds % 60
    minutes = (total_seconds // 60) % 60
    hours = total_seconds // 3600
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"




def format_hms_ms(ms: int | None) -> str:
    if ms is None or ms < 0:
        return "—"
    total_seconds = int(ms) // 1000
    seconds = total_seconds % 60
    minutes = (total_seconds // 60) % 60
    hours = total_seconds // 3600
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def format_codec_short(codec_name: str | None) -> str:
    raw = (codec_name or "").strip().lower()
    if not raw:
        return "—"
    mapping = {
        "h264": "H.264",
        "avc": "H.264",
        "avc1": "H.264",
        "hevc": "H.265",
        "h265": "H.265",
        "hvc1": "H.265",
        "hev1": "H.265",
        "vp8": "VP8",
        "vp9": "VP9",
        "av1": "AV1",
        "mpeg4": "MPEG-4",
        "mpeg2video": "MPEG-2",
        "mjpeg": "MJPEG",
        "aac": "AAC",
        "mp3": "MP3",
        "opus": "Opus",
        "vorbis": "Vorbis",
        "flac": "FLAC",
        "ac3": "AC-3",
        "eac3": "E-AC-3",
    }
    if raw in mapping:
        return mapping[raw]
    if raw.startswith("pcm_"):
        return "PCM"
    return raw.upper()


def display_aspect_ratio(meta: VideoMeta) -> float:
    sar = meta.sar if (math.isfinite(meta.sar) and meta.sar > 0) else 1.0
    dar = (meta.width * sar) / max(1, meta.height)
    return (1.0 / dar) if (meta.rotation % 180) != 0 else dar


def format_container_name(format_name: str, file_name: str = "") -> str:
    """Traduz format_name bruto do FFprobe (ex.: mov,mp4,3gp,3g2,mj2) para rotulo amigavel."""
    ext = Path(file_name).suffix.lstrip(".").strip().lower() if file_name else ""
    tokens = [t.strip().lower() for t in (format_name or "").split(",") if t.strip()]
    if not tokens:
        return ext.upper() if ext else "desconhecido"
    if "mp4" in tokens or "mov" in tokens:
        mapping = {"mov": "MOV", "m4v": "M4V", "3gp": "3GP", "3g2": "3G2", "mj2": "MJ2", "mp4": "MP4"}
        if ext in mapping:
            return mapping[ext]
        return "MP4" if "mp4" in tokens else "MOV"
    if "matroska" in tokens or "webm" in tokens:
        if ext == "webm":
            return "WebM"
        if ext in ("mkv", "mka", "mks"):
            return "MKV"
        return "WebM" if ("webm" in tokens and "matroska" not in tokens) else "MKV"
    if "avi" in tokens:
        return "AVI"
    if "mpegts" in tokens:
        return "MPEG-TS"
    if "flv" in tokens:
        return "FLV"
    if "ogg" in tokens:
        return "OGG"
    if "asf" in tokens:
        return "WMV" if ext == "wmv" else "ASF"
    if "mpeg" in tokens:
        return "MPEG"
    if ext and ext in tokens:
        return ext.upper()
    return tokens[0].upper()


def format_resolution_label(res: Resolution, *, custom: bool = False) -> str:
    if custom:
        return f"{res.width} × {res.height} (Custom)"
    suffix = " (Atual)" if res.short_edge is None else ""
    return f"{res.width} × {res.height}{suffix}"


def format_fps_label(meta: VideoMeta, fps: int | None) -> str:
    if fps is not None:
        return f"{fps} FPS"
    if meta.fps is not None and math.isfinite(meta.fps) and meta.fps > 0:
        return f"{format_decimal(meta.fps)} FPS (Atual)"
    return "Cadência original (Atual)"


def format_codec_label(codec: Codec) -> str:
    if codec == Codec.H264:
        return "H.264"
    return "H.265 (HEVC)"


def format_audio_label(audio: AudioMode) -> str:
    return {
        AudioMode.COPY: "Original",
        AudioMode.NONE: "Sem áudio",
        AudioMode.AAC96: "AAC 96 kbps",
        AudioMode.AAC128: "AAC 128 kbps",
        AudioMode.AAC192: "AAC 192 kbps",
    }[audio]


def format_speed_label(speed: Speed) -> str:
    return {
        Speed.FAST: "Rápida",
        Speed.BALANCED: "Equilibrada",
        Speed.SLOW: "Lenta",
    }[speed]


def format_preset_label(preset: Preset) -> str:
    return {
        Preset.CURRENT: "Atual",
        Preset.BALANCED: "Equilibrado",
        Preset.SHARE: "Compartilhar",
        Preset.MAXIMUM: "Máx. compressão",
    }[preset]


def format_preset_description(preset: Preset) -> str:
    return {
        Preset.CURRENT: "Mantém resolução, FPS e qualidade originais (cópia direta quando já for compatível com MP4).",
        Preset.BALANCED: "Até 720p · até 30 FPS — boa qualidade visual com redução moderada de tamanho.",
        Preset.SHARE: "Até 480p · até 24 FPS — arquivo leve para compartilhar em mensageiros e e-mail.",
        Preset.MAXIMUM: "Até 240p · até 15 FPS · áudio 96 kbps — prioridade máxima para reduzir o tamanho.",
    }[preset]


def format_bitrate_option_label(meta: VideoMeta, config: ConversionConfig, index: int, bps: int | None) -> str:
    if bps is None:
        auto_cfg = replace(config, video_bps=None)
        auto_val = reference_bps(meta) if copies_video(meta, auto_cfg) else auto_video_bps(meta, auto_cfg)
        return f"Automático (~{format_bitrate(auto_val)})" if auto_val else "Automático"
    suffix_map = {
        1: " (alto)",
        2: " (médio)",
        3: " (menor)",
        4: " (mín.)",
    }
    return f"{format_bitrate(bps)}{suffix_map.get(index, '')}"


def format_bitrate_summary(meta: VideoMeta, config: ConversionConfig, est_video_bps: int | None) -> str:
    if config.video_bps is not None:
        return f"{format_bitrate(config.video_bps)} (Manual)"
    if est_video_bps:
        return f"Automático (~{format_bitrate(est_video_bps)})"
    return "Automático"


def format_original_details(meta: VideoMeta, file_name: str) -> str:
    orig = resolutions(meta)[0]
    aspect = display_aspect_ratio(meta)
    size_str = format_bytes(meta.size_bytes) if meta.size_bytes is not None else "—"
    dur_str = format_hms_ms(meta.duration_ms)
    fps_str = format_decimal(meta.fps) if (meta.fps is not None and math.isfinite(meta.fps) and meta.fps > 0) else "—"
    ref = reference_bps(meta)
    bitrate_str = format_bitrate(ref) if ref else "—"
    codec_str = format_codec_short(meta.video_codec)
    if meta.audio_index is None:
        audio_str = "Sem áudio"
    else:
        acodec = format_codec_short(meta.audio_codec)
        audio_str = f"{acodec}, {format_bitrate(meta.audio_bps)}" if (meta.audio_bps and meta.audio_bps > 0) else acodec
    fmt_str = format_container_name(meta.format_name, file_name)
    return (
        f"Tamanho: {size_str}\n"
        f"Duração: {dur_str}\n"
        f"Resolução: {orig.width} × {orig.height} ({format_decimal(aspect)}:1)\n"
        f"FPS: {fps_str}\n"
        f"Bitrate: {bitrate_str}\n"
        f"Codec: {codec_str}\n"
        f"Formato: {fmt_str}\n"
        f"Áudio: {audio_str}"
    )


def format_estimate_summary(
    meta: VideoMeta,
    config: ConversionConfig,
    caps: EncoderCaps,
    est: SizeEstimate,
) -> str:
    lines: list[str] = []
    if est.bytes is not None and meta.size_bytes is not None:
        lines.append(f"Tamanho: {format_bytes(meta.size_bytes)} → {format_bytes(est.bytes)}")
    elif est.bytes is not None:
        lines.append(f"Estimado: {format_bytes(est.bytes)}")
    else:
        lines.append("Estimado: indisponível")

    if est.saved_bytes is not None and est.saved_percent is not None:
        prefix = "Aumento" if est.saved_bytes < 0 else "Economia"
        lines.append(f"{prefix}: {format_bytes(abs(est.saved_bytes))} ({format_decimal(abs(est.saved_percent))}%)")
    return "\n".join(lines)


def format_statistics(
    *,
    elapsed_ms: int,
    media_duration_ms: int | None,
    original_size_bytes: int | None,
    output_size_bytes: int,
    ffmpeg_speed: float | None = None,
    encoder_used: str | None = None,
    used_cpu_fallback: bool = False,
    parallel_segments: int | None = None,
    parallel_workers: int | None = None,
    used_sequential_fallback: bool = False,
    output_meta: VideoMeta | None = None,
) -> str:
    """Formata as estatisticas reais obtidas apos a conversao."""
    safe_elapsed = max(1, int(elapsed_ms))
    safe_output = max(0, int(output_size_bytes))
    lines = [f"Tempo de processamento: {format_duration_ms(safe_elapsed)}"]
    if media_duration_ms is not None and media_duration_ms > 0:
        lines.append(f"Mídia processada: {format_duration_ms(media_duration_ms)}")
        efficiency = (media_duration_ms / 1000.0) / max(0.001, safe_elapsed / 1000.0)
        lines.append(f"Eficiência: {efficiency:.2f}x")
    if ffmpeg_speed is not None and math.isfinite(ffmpeg_speed) and ffmpeg_speed > 0.0:
        lines.append(f"Velocidade de processamento: {ffmpeg_speed:.2f}x")
    if original_size_bytes is not None and original_size_bytes > 0:
        lines.append(f"Tamanho original: {format_bytes(original_size_bytes)}")
    lines.append(f"Tamanho convertido: {format_bytes(safe_output)}")
    if original_size_bytes is not None and original_size_bytes > 0:
        diff = original_size_bytes - safe_output
        pct = abs(diff * 100.0 / original_size_bytes)
        if diff >= 0:
            lines.append(f"Redução absoluta: {format_bytes(diff)}")
            lines.append(f"Redução percentual: {format_decimal(pct)}%")
        else:
            lines.append(f"Aumento absoluto: {format_bytes(abs(diff))}")
            lines.append(f"Aumento percentual: +{format_decimal(pct)}%")
    if output_meta is not None:
        out_res = resolutions(output_meta)[0]
        out_fps = f"{format_decimal(output_meta.fps)} FPS" if (output_meta.fps and math.isfinite(output_meta.fps)) else "FPS indisponível"
        out_bps = format_bitrate(reference_bps(output_meta))
        out_codec = (output_meta.video_codec or "desconhecido").upper()
        audio_part = (
            "sem áudio"
            if output_meta.audio_index is None
            else f"áudio {(output_meta.audio_codec or 'desconhecido').upper()}"
            + (f" {format_bitrate(output_meta.audio_bps)}" if output_meta.audio_bps else "")
        )
        lines.append(
            f"Saída real: {out_res.width} × {out_res.height} · {out_fps} · {out_bps} · {out_codec} · {audio_part}"
        )
    enc = (encoder_used or "").strip()
    if enc:
        if enc == "copy":
            enc_label = "copy (sem recodificar)"
        elif used_sequential_fallback and used_cpu_fallback:
            enc_label = f"{enc} (fallback sequencial + CPU)"
        elif used_sequential_fallback:
            enc_label = f"{enc} (fallback sequencial)"
        elif used_cpu_fallback:
            enc_label = f"{enc} (fallback automático para CPU)"
        else:
            enc_label = enc
        lines.append(f"Encoder: {enc_label}")
    if parallel_segments and parallel_segments > 0 and parallel_workers and parallel_workers > 0:
        lines.append(f"Paralelo: {parallel_segments} trechos ({parallel_workers} processos)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Regras puras para modo lote (batch)
# ---------------------------------------------------------------------------

def batch_resolutions(metas: list[VideoMeta]) -> list[int | None]:
    """Degraus comuns estritamente abaixo da maior aresta menor do lote; None = original por video."""
    if not metas:
        return [None]
    max_short = max(min(resolutions(m)[0].width, resolutions(m)[0].height) for m in metas)
    return [None] + [edge for edge in _STANDARD_EDGES if edge < max_short]


def batch_frame_rates(metas: list[VideoMeta]) -> list[int | None]:
    """FPS padrao estritamente abaixo do maior FPS do lote; None = original por video."""
    max_fps = max(
        (m.fps for m in metas if m.fps is not None and math.isfinite(m.fps) and m.fps > 0),
        default=0.0,
    )
    return [None] + [rate for rate in _STANDARD_FPS if rate < max_fps]


def batch_codecs(metas: list[VideoMeta], caps: EncoderCaps) -> list[Codec]:
    if not metas:
        return [Codec.H264]
    present = {normalize_codec(m.video_codec) for m in metas}
    result: list[Codec] = []
    for codec in Codec:
        if codec.stream in present or any(
            caps.encoder(
                codec,
                duration_s=(meta.duration_ms or 0) / 1000.0,
                width=resolutions(meta)[0].width,
                height=resolutions(meta)[0].height,
            ) is not None
            for meta in metas
        ):
            result.append(codec)
    return result or [Codec.H264]


def batch_audio_options(metas: list[VideoMeta], caps: EncoderCaps) -> list[AudioMode]:
    has_audio = any(m.audio_index is not None for m in metas)
    if not has_audio:
        return [AudioMode.NONE]
    result: list[AudioMode] = [AudioMode.COPY]
    if caps.aac:
        result.extend([AudioMode.AAC96, AudioMode.AAC128, AudioMode.AAC192])
    result.append(AudioMode.NONE)
    return result


def batch_bitrates(metas: list[VideoMeta], shared: ConversionConfig) -> list[int | None]:
    """Alvos manuais de bitrate representativos para o lote (baseados no maior teto do conjunto)."""
    if not metas:
        return [None]
    ceilings: list[float] = []
    refs: list[int] = []
    for meta in metas:
        try:
            adapted, _ = adapt_config_for_video(meta, EncoderCaps(), shared)
        except ValueError:
            continue
        ceilings.append(output_ceiling(meta, adapted))
        ref = reference_bps(meta)
        if ref is not None and ref > 0:
            refs.append(ref)
    if not ceilings:
        return [None]
    ceiling = max(ceilings)
    max_ref = max(refs) if refs else None
    ceiling_int = max(1, _round_half_up(ceiling))
    max_allowed = min(ceiling_int, max_ref) if max_ref is not None else ceiling_int
    manual: list[int] = []
    for factor in (0.90, 0.65, 0.45, 0.28):
        if ceiling < 10_000.0:
            val = _clamp_int(_round_half_up(ceiling * factor), 1, max_allowed)
        else:
            val = min(max_allowed, max(1, _round_half_up(ceiling * factor / 10_000.0)) * 10_000)
        if val not in manual:
            manual.append(val)
    return [None, *manual]


def build_batch_preset(metas: list[VideoMeta], caps: EncoderCaps, preset: Preset) -> ConversionConfig:
    """Monta a configuracao compartilhada de um preset para exibicao e aplicacao em lote."""
    avail_codecs = batch_codecs(metas, caps)
    codec = Codec.H264 if Codec.H264 in avail_codecs else avail_codecs[0]
    audio_opts = batch_audio_options(metas, caps)
    if preset == Preset.MAXIMUM:
        audio = AudioMode.AAC96 if AudioMode.AAC96 in audio_opts else (AudioMode.COPY if AudioMode.COPY in audio_opts else AudioMode.NONE)
    else:
        audio = AudioMode.COPY if AudioMode.COPY in audio_opts else (AudioMode.AAC128 if AudioMode.AAC128 in audio_opts else AudioMode.NONE)

    copy_shared = ConversionConfig(codec=codec, audio=audio, auto_profile=AutoProfile.ORIGINAL)
    if preset == Preset.CURRENT:
        return copy_shared

    short_map = {Preset.MAXIMUM: 240, Preset.SHARE: 480, Preset.BALANCED: 720}
    fps_map = {Preset.MAXIMUM: 15, Preset.SHARE: 24, Preset.BALANCED: 30}
    profile_map = {
        Preset.MAXIMUM: AutoProfile.MAXIMUM,
        Preset.SHARE: AutoProfile.COMPACT,
        Preset.BALANCED: AutoProfile.BALANCED,
    }
    target_short = short_map[preset]
    max_fps = fps_map[preset]
    edge = next((e for e in batch_resolutions(metas) if e is not None and e <= target_short), None)
    fps = next((f for f in batch_frame_rates(metas) if f is not None and f <= max_fps), None)
    candidate = ConversionConfig(
        codec=codec,
        short_edge=edge,
        fps=fps,
        video_bps=None,
        audio=audio,
        auto_profile=profile_map[preset],
    )
    viable = any(
        caps.encoder(
            codec,
            duration_s=(meta.duration_ms or 0) / 1000.0,
            width=resolutions(meta)[0].width,
            height=resolutions(meta)[0].height,
        ) is not None
        for meta in metas
    )
    if not viable:
        return copy_shared
    return candidate


def _fit_custom_box_preserving_aspect(orig: Resolution, cw: int, ch: int) -> tuple[int | None, int | None, bool]:
    """Adapta dimensoes customizadas a orientacao/proporcao do video sem ampliar."""
    if orig.width >= orig.height:
        lim_w, lim_h = max(cw, ch), min(cw, ch)
    else:
        lim_w, lim_h = min(cw, ch), max(cw, ch)
    if orig.width <= lim_w and orig.height <= lim_h:
        return None, None, True
    scale = min(lim_w / orig.width, lim_h / orig.height)
    w = max(MIN_CUSTOM_DIMENSION, _round_half_up(orig.width * scale / 2.0) * 2)
    h = max(MIN_CUSTOM_DIMENSION, _round_half_up(orig.height * scale / 2.0) * 2)
    w = min(w, orig.width - (orig.width % 2)) if orig.width >= MIN_CUSTOM_DIMENSION else max(2, orig.width)
    h = min(h, orig.height - (orig.height % 2)) if orig.height >= MIN_CUSTOM_DIMENSION else max(2, orig.height)
    if w == orig.width and h == orig.height:
        return None, None, True
    return w, h, (w != cw or h != ch)


def adapt_config_for_video(
    meta: VideoMeta,
    caps: EncoderCaps,
    shared: ConversionConfig,
    *,
    preset: Preset | None = None,
) -> tuple[ConversionConfig, tuple[str, ...]]:
    """Adapta uma configuracao compartilhada do lote as restricoes individuais de um video.

    Garante: nunca ampliar resolucao, nunca aumentar FPS, preservar proporcao e
    orientacao, adaptar audio incompativel/ausente e respeitar capacidades de encoder.
    """
    notes: list[str] = []
    orig = resolutions(meta)[0]
    orig_short = min(orig.width, orig.height)
    duration_s = (meta.duration_ms or 0) / 1000.0

    if preset is not None:
        base = build_preset(meta, caps, preset)
        adapted = replace(base, speed=shared.speed)
        if preset != Preset.CURRENT:
            short_target = {Preset.BALANCED: 720, Preset.SHARE: 480, Preset.MAXIMUM: 240}[preset]
            fps_target = {Preset.BALANCED: 30, Preset.SHARE: 24, Preset.MAXIMUM: 15}[preset]
            if orig_short <= short_target and adapted.short_edge is None:
                notes.append(f"resolução mantida ({orig_short}p)")
            if meta.fps is not None and meta.fps <= fps_target and adapted.fps is None:
                notes.append(f"FPS mantido ({format_decimal(meta.fps)})")
        if meta.audio_index is None:
            notes.append("sem áudio")
        elif adapted.audio == AudioMode.AAC128 and (meta.audio_codec or "").lower() != "aac" and preset != Preset.MAXIMUM:
            notes.append("áudio → AAC 128k")
        return adapted, tuple(notes)

    # 1. Codec
    avail_codecs = codecs(meta, caps)
    codec = shared.codec if shared.codec in avail_codecs else default_codec(meta, caps)
    if codec != shared.codec:
        notes.append(f"codec → {format_codec_label(codec)}")

    # 2. Audio
    avail_audio = audio_options(meta, caps)
    if meta.audio_index is None:
        audio = AudioMode.NONE
        if shared.audio != AudioMode.NONE:
            notes.append("sem áudio")
    elif shared.audio in avail_audio:
        audio = shared.audio
    elif shared.audio == AudioMode.COPY and AudioMode.AAC128 in avail_audio:
        audio = AudioMode.AAC128
        notes.append("áudio → AAC 128k")
    else:
        audio = default_audio(meta, caps)
        if audio != shared.audio:
            notes.append(f"áudio → {format_audio_label(audio)}")

    # 3. Resolucao (nunca amplia e preserva proporcao/orientacao)
    short_edge: int | None = None
    custom_w: int | None = None
    custom_h: int | None = None
    custom_values = False
    if shared.custom_width is not None and shared.custom_height is not None:
        cw, ch, was_adapted = _fit_custom_box_preserving_aspect(orig, shared.custom_width, shared.custom_height)
        custom_w, custom_h = cw, ch
        if cw is None and ch is None:
            notes.append(f"resolução mantida ({orig.width}×{orig.height})")
        elif was_adapted:
            notes.append(f"proporção → {cw}×{ch}")
            custom_values = True
        else:
            custom_values = True
    elif shared.short_edge is not None:
        valid_edges = {r.short_edge for r in resolutions(meta) if r.short_edge is not None}
        if shared.short_edge in valid_edges:
            short_edge = shared.short_edge
        else:
            short_edge = None
            notes.append(f"resolução mantida ({orig_short}p)")

    # 4. FPS (nunca aumenta acima do original)
    fps: int | None = None
    if shared.fps is not None:
        orig_fps = meta.fps if (meta.fps is not None and math.isfinite(meta.fps) and meta.fps > 0) else 0.0
        if orig_fps <= 0 or shared.fps >= orig_fps:
            fps = None
            if orig_fps > 0:
                notes.append(f"FPS mantido ({format_decimal(orig_fps)})")
            else:
                notes.append("FPS original")
        elif shared.fps in frame_rates(meta):
            fps = shared.fps
        else:
            fps = shared.fps
            custom_values = True

    # 5. Bitrate (nao supera o original quando nao custom)
    video_bps = shared.video_bps
    if video_bps is not None:
        ref = reference_bps(meta)
        if not shared.custom_values and ref is not None and video_bps > ref:
            video_bps = ref
            notes.append("bitrate limitado ao original")
        elif shared.custom_values:
            custom_values = True

    adapted = ConversionConfig(
        codec=codec,
        short_edge=short_edge,
        fps=fps,
        video_bps=video_bps,
        audio=audio,
        speed=shared.speed,
        auto_profile=shared.auto_profile,
        custom_width=custom_w,
        custom_height=custom_h,
        custom_values=custom_values,
    )
    # Sem encoder disponivel para o codec escolhido -> copia direta apenas.
    # Dimensoes e duracao do proprio item entram na decisao (NVENC < 160 px).
    if not copies_video(meta, adapted):
        size = target_resolution(meta, adapted)
        if caps.encoder(adapted.codec, duration_s=duration_s, width=size.width, height=size.height) is None:
            notes.append("cópia direta (sem encoder)")
            return (
                ConversionConfig(
                    codec=codec,
                    audio=audio,
                    speed=shared.speed,
                    auto_profile=AutoProfile.ORIGINAL,
                ),
                tuple(notes),
            )
    return adapted, tuple(notes)


def plan_batch(
    metas: list[VideoMeta],
    caps: EncoderCaps,
    shared: ConversionConfig,
    *,
    preset: Preset | None = None,
) -> BatchEstimate:
    """Planeja e estima a conversao em lote para todos os arquivos selecionados."""
    plans: list[BatchItemPlan] = []
    total_dur = 0
    has_all_dur = bool(metas)
    total_orig = 0
    has_all_orig = bool(metas)
    total_est = 0
    has_all_est = bool(metas)
    encoders_seen: list[str] = []

    for meta in metas:
        cfg, notes = adapt_config_for_video(meta, caps, shared, preset=preset)
        size = target_resolution(meta, cfg)
        est = estimate(meta, cfg, caps)
        copy = copies_video(meta, cfg)
        duration_s = (meta.duration_ms or 0) / 1000.0
        enc = "copy" if copy else caps.encoder(cfg.codec, duration_s=duration_s, width=size.width, height=size.height)
        if enc and enc not in encoders_seen:
            encoders_seen.append(enc)
        plans.append(
            BatchItemPlan(
                meta=meta,
                config=cfg,
                target_resolution=size,
                estimate=est,
                encoder_name=enc,
                is_copy=copy,
                adaptations=notes,
            )
        )
        if meta.duration_ms is not None and meta.duration_ms >= 0:
            total_dur += meta.duration_ms
        else:
            has_all_dur = False
        if meta.size_bytes is not None and meta.size_bytes > 0:
            total_orig += meta.size_bytes
        else:
            has_all_orig = False
        if est.bytes is not None:
            total_est += est.bytes
        else:
            has_all_est = False

    orig_val = total_orig if has_all_orig else (total_orig if total_orig > 0 else None)
    est_val = total_est if has_all_est else None
    saved = (orig_val - est_val) if (orig_val is not None and est_val is not None) else None
    saved_pct = (100.0 * saved / orig_val) if (saved is not None and orig_val) else None
    enc_summary = " / ".join(encoders_seen) if encoders_seen else "indisponível"
    return BatchEstimate(
        count=len(metas),
        total_duration_ms=total_dur if has_all_dur else (total_dur if total_dur > 0 else None),
        total_original_bytes=orig_val,
        total_estimated_bytes=est_val,
        saved_bytes=saved,
        saved_percent=saved_pct,
        items=tuple(plans),
        encoders_summary=enc_summary,
    )


def format_batch_resolution_label(
    edge: int | None,
    *,
    custom_dims: tuple[int, int] | None = None,
) -> str:
    if custom_dims is not None:
        return f"Até {custom_dims[0]} × {custom_dims[1]} (Custom)"
    if edge is None:
        return "Original (cada vídeo)"
    return f"Até {edge}p"


def format_batch_fps_label(fps: int | None, *, custom: bool = False) -> str:
    if fps is None:
        return "Original (cada vídeo)"
    suffix = " (Custom)" if custom else ""
    return f"Até {fps} FPS{suffix}"


def format_batch_bitrate_option_label(index: int, bps: int | None) -> str:
    if bps is None:
        return "Automático (por vídeo)"
    suffix_map = {
        1: " (alto)",
        2: " (médio)",
        3: " (menor)",
        4: " (mín.)",
    }
    return f"Até {format_bitrate(bps)}{suffix_map.get(index, '')}"


def format_batch_bitrate_summary(config: ConversionConfig) -> str:
    if config.video_bps is not None:
        prefix = "" if config.custom_values else "Até "
        return f"{prefix}{format_bitrate(config.video_bps)} (Manual)"
    return "Automático (por vídeo)"


def format_batch_info(metas: list[VideoMeta]) -> str:
    total_dur = sum((m.duration_ms or 0) for m in metas)
    has_dur = any(m.duration_ms is not None and m.duration_ms > 0 for m in metas)
    total_size = sum((m.size_bytes or 0) for m in metas)
    has_size = any(m.size_bytes is not None and m.size_bytes > 0 for m in metas)
    return (
        f"Vídeos selecionados: {len(metas)}\n"
        f"Duração total: {format_hms_ms(total_dur) if has_dur else '—'}\n"
        f"Tamanho total: {format_bytes(total_size) if has_size else '—'}"
    )


def format_batch_estimate_summary(
    batch_est: BatchEstimate,
    *,
    shared_config: ConversionConfig | None = None,
) -> str:
    lines: list[str] = []
    if batch_est.total_estimated_bytes is not None and batch_est.total_original_bytes is not None:
        lines.append(
            f"Tamanho: {format_bytes(batch_est.total_original_bytes)} → {format_bytes(batch_est.total_estimated_bytes)}"
        )
    elif batch_est.total_estimated_bytes is not None:
        lines.append(f"Estimado: {format_bytes(batch_est.total_estimated_bytes)}")
    else:
        lines.append("Estimado: indisponível")

    if batch_est.saved_bytes is not None and batch_est.saved_percent is not None:
        prefix = "Aumento" if batch_est.saved_bytes < 0 else "Economia"
        lines.append(
            f"{prefix}: {format_bytes(abs(batch_est.saved_bytes))} ({format_decimal(abs(batch_est.saved_percent))}%)"
        )
    return "\n".join(lines)


def format_batch_statistics(
    *,
    elapsed_ms: int,
    total_count: int,
    succeeded_count: int,
    failed_count: int,
    cancelled_count: int = 0,
    media_duration_ms: int = 0,
    original_size_bytes: int = 0,
    output_size_bytes: int = 0,
    encoders_used: list[str] | None = None,
    parallel_files_workers: int | None = None,
) -> str:
    safe_elapsed = max(1, int(elapsed_ms))
    lines = [
        f"Lote concluído: {succeeded_count} de {total_count} convertido(s)"
        + (f" · {failed_count} falha(s)" if failed_count else "")
        + (f" · {cancelled_count} cancelado(s)" if cancelled_count else ""),
        f"Tempo total: {format_duration_ms(safe_elapsed)}",
    ]
    if media_duration_ms > 0:
        lines.append(f"Mídia processada: {format_duration_ms(media_duration_ms)}")
        efficiency = (media_duration_ms / 1000.0) / max(0.001, safe_elapsed / 1000.0)
        lines.append(f"Eficiência: {efficiency:.2f}x")
    if original_size_bytes > 0:
        lines.append(f"Tamanho original: {format_bytes(original_size_bytes)}")
    lines.append(f"Tamanho convertido: {format_bytes(max(0, output_size_bytes))}")
    if original_size_bytes > 0:
        diff = original_size_bytes - output_size_bytes
        pct = abs(diff * 100.0 / original_size_bytes)
        if diff >= 0:
            lines.append(f"Economia: {format_bytes(diff)} ({format_decimal(pct)}%)")
        else:
            lines.append(f"Aumento: {format_bytes(abs(diff))} (+{format_decimal(pct)}%)")
    if encoders_used:
        unique_encs = list(dict.fromkeys(e for e in encoders_used if e))
        if unique_encs:
            lines.append(f"Modo: {' / '.join(unique_encs)}")
    if parallel_files_workers and parallel_files_workers >= 2:
        lines.append(f"Paralelo por arquivos: {parallel_files_workers} simultâneos")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Serializacao JSON pura (checkpoint / RecoveryJob / worker_options)
# ---------------------------------------------------------------------------

def meta_to_dict(meta: VideoMeta) -> dict[str, Any]:
    return {
        "width": meta.width,
        "height": meta.height,
        "video_index": meta.video_index,
        "video_codec": meta.video_codec,
        "audio_index": meta.audio_index,
        "audio_codec": meta.audio_codec,
        "duration_ms": meta.duration_ms,
        "size_bytes": meta.size_bytes,
        "video_bps": meta.video_bps,
        "audio_bps": meta.audio_bps,
        "fps": meta.fps,
        "sar": meta.sar,
        "rotation": meta.rotation,
        "format_name": meta.format_name,
        "total_bps": meta.total_bps,
        "audio_rate": meta.audio_rate,
        "audio_channels": meta.audio_channels,
        "pix_fmt": meta.pix_fmt,
    }


def meta_from_dict(data: dict[str, Any]) -> VideoMeta:
    return VideoMeta(
        width=int(data["width"]),
        height=int(data["height"]),
        video_index=int(data["video_index"]),
        video_codec=str(data.get("video_codec") or ""),
        audio_index=int(data["audio_index"]) if data.get("audio_index") is not None else None,
        audio_codec=str(data["audio_codec"]) if data.get("audio_codec") is not None else None,
        duration_ms=int(data["duration_ms"]) if data.get("duration_ms") is not None else None,
        size_bytes=int(data["size_bytes"]) if data.get("size_bytes") is not None else None,
        video_bps=int(data["video_bps"]) if data.get("video_bps") is not None else None,
        audio_bps=int(data["audio_bps"]) if data.get("audio_bps") is not None else None,
        fps=float(data["fps"]) if data.get("fps") is not None else None,
        sar=float(data.get("sar", 1.0)),
        rotation=int(data.get("rotation", 0)),
        format_name=str(data.get("format_name") or ""),
        total_bps=int(data["total_bps"]) if data.get("total_bps") is not None else None,
        audio_rate=int(data["audio_rate"]) if data.get("audio_rate") is not None else None,
        audio_channels=int(data["audio_channels"]) if data.get("audio_channels") is not None else None,
        pix_fmt=str(data.get("pix_fmt") or ""),
    )


def thread_overrides_to_dict(overrides: ThreadOverrides) -> dict[str, int | None]:
    return {"decoder": overrides.decoder, "encoder": overrides.encoder, "filters": overrides.filters}


def thread_overrides_from_dict(data: Any) -> ThreadOverrides:
    """Carrega numeros inteiros (ou strings numericas); invalido volta ao padrao SIG."""
    if not isinstance(data, dict):
        return ThreadOverrides()
    return ThreadOverrides(
        decoder=_parse_thread_override(data.get("decoder")),
        encoder=_parse_thread_override(data.get("encoder")),
        filters=_parse_thread_override(data.get("filters")),
    )


def config_to_dict(config: ConversionConfig) -> dict[str, Any]:
    return {
        "codec": config.codec.name,
        "short_edge": config.short_edge,
        "fps": config.fps,
        "video_bps": config.video_bps,
        "audio": config.audio.name,
        "speed": config.speed.name,
        "auto_profile": config.auto_profile.name,
        "custom_width": config.custom_width,
        "custom_height": config.custom_height,
        "custom_values": config.custom_values,
    }


def config_from_dict(data: dict[str, Any]) -> ConversionConfig:
    return ConversionConfig(
        codec=Codec[str(data["codec"])],
        short_edge=int(data["short_edge"]) if data.get("short_edge") is not None else None,
        fps=int(data["fps"]) if data.get("fps") is not None else None,
        video_bps=int(data["video_bps"]) if data.get("video_bps") is not None else None,
        audio=AudioMode[str(data["audio"])],
        speed=Speed[str(data["speed"])],
        auto_profile=AutoProfile[str(data["auto_profile"])],
        custom_width=int(data["custom_width"]) if data.get("custom_width") is not None else None,
        custom_height=int(data["custom_height"]) if data.get("custom_height") is not None else None,
        custom_values=bool(data.get("custom_values", False)),
    )
