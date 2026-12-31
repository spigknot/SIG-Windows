"""Perfis imutáveis de mídia e aceleração, avisos da fonte e regras de cópia de áudio."""
from dataclasses import dataclass


@dataclass(frozen=True)
class VideoAcceleration:
    key: str
    label: str
    encoder: str


@dataclass(frozen=True)
class AudioTrackProfile:
    """Perfil de UMA faixa de áudio da entrada (uma por stream).

    Motivo: o MediaProfile único expõe só a primeira faixa, e usá-lo para
    reencodar todas impõe taxa, canais e bitrate errados às demais (medido:
    faixa B estéreo/48 kHz saía mono/44,1 kHz).
    """

    index: int
    codec: str
    bitrate: str
    rate: int
    channels: int
    layout: str
    default: bool = False
    language: str = ""


@dataclass(frozen=True)
class MediaProfile:
    """Características da mídia usadas quando uma operação precisa reencodar."""

    duration: float
    has_audio: bool
    width: int
    height: int
    fps: str
    video_bitrate: str
    audio_bitrate: str
    audio_rate: int
    audio_channels: int
    audio_layout: str
    has_video: bool = True
    rotation: int = 0
    audio_codec: str = ""
    video_codec: str = ""
    pix_fmt: str = ""
    timebase: str = ""
    sar: str = ""
    audio_streams: int = 0
    subtitle_streams: int = 0
    data_streams: int = 0
    audio_tracks: tuple["AudioTrackProfile", ...] = ()
    # F-roteiro (T12): taxa media (`tbr`) da fonte. Quando difere do `fps`
    # (r_frame_rate), a fonte tem taxa VARIAVEL — e reencodar a converte em taxa
    # fixa; isso precisa ser avisado, nunca silencioso.
    average_rate: str = ""
    # F-roteiro (T12): atraso do audio em relacao ao video na FONTE (o banner
    # mostra "start X" na linha do audio). Um offset intencional nao pode
    # desaparecer sem aviso quando a saida normaliza os dois streams.
    audio_start_seconds: float = 0.0
    container_start_seconds: float = 0.0
    audio_sample_fmt: str = ""
    audio_bits_per_raw_sample: int = 0
    # Contagens e índices reais dos streams lidos por `_probe_media` (ffmpeg -i).
    # `video_streams` ignora capas `(attached pic)`; `data_streams` não soma anexos.
    video_streams: int = 0
    attachment_streams: int = 0
    video_index: int | None = None
    audio_index: int | None = None

    # Mantém compatibilidade com as rotinas existentes que tratam o perfil como tupla.
    def __iter__(self):
        yield from (self.duration, self.has_audio, self.width, self.height, self.fps)

    def __getitem__(self, index: int):
        return (self.duration, self.has_audio, self.width, self.height, self.fps)[index]


# Codecs que podem ser COPIADOS (sem reencodar) ao extrair áudio, por
# extensão aceita pelo app. Espelha o canCopyAudioWithoutConversion do Android.
EXTRACT_COPY_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "aac": ("m4a", "aac"),
    "mp3": ("mp3",),
    "opus": ("opus",),
    "vorbis": ("ogg",),
    "flac": ("flac",),
}


def extract_can_copy(
    media: MediaProfile,
    extension: str,
    rate: str,
    channels: str,
    has_trim: bool,
) -> bool:
    """Cópia sem perdas só quando o pedido é o PRÓPRIO stream.

    Mesmo codec (extensão compatível), mesma taxa e mesmos canais e SEM recorte
    — recorte exige reencodar (stream copy não corta por amostras com precisão).
    Era o comportamento do Android; no Windows o Extrair sempre reencodava.
    """
    if has_trim:
        return False
    codec = (media.audio_codec or "").lower()
    if not codec:
        return False
    if codec.startswith("pcm_"):
        compativeis: tuple[str, ...] = ("wav",)
    else:
        compativeis = EXTRACT_COPY_EXTENSIONS.get(codec, ())
    if not compativeis or extension.lower() not in compativeis:
        return False
    try:
        if rate and int(str(rate)) != int(media.audio_rate):
            return False
        if channels and int(str(channels)) != int(media.audio_channels):
            return False
    except (TypeError, ValueError):
        return False
    return True


def audio_offset_warning(
    audio_start_seconds: float,
    container_start_seconds: float = 0.0,
    tolerance_ms: float = 60.0,
) -> str | None:
    """Aviso quando o áudio da fonte começa deslocado do vídeo (T12).

    A comparação é com o início do CONTÊINER (o começo do vídeo), não com zero:
    um arquivo com PTS inicial deslocado tem os dois streams juntos e não é um
    offset de A/V. Um offset pequeno é ancoragem de pacote; um grande costuma ser
    intencional — e a saída deste app normaliza os dois streams no início.
    Medido: fonte com o áudio 176 ms depois do vídeo saiu com os dois em 0.000.
    """
    try:
        atraso_ms = (float(audio_start_seconds) - float(container_start_seconds)) * 1000.0
    except (TypeError, ValueError):
        return None
    if abs(atraso_ms) <= tolerance_ms:
        return None
    return (
        f"Na fonte, o áudio começa {atraso_ms:.0f} ms depois do vídeo: a saída "
        "normaliza os dois streams no início e o deslocamento não é mantido."
    )


def variable_rate_warning(fps: str, average_rate: str) -> str | None:
    """Aviso quando a fonte tem taxa de quadros VARIÁVEL (T12).

    O banner do ffmpeg mostra 'r_frame_rate fps' e 'tbr' (a taxa média). Quando
    diferem, a fonte é VFR — e reencodar converte para taxa fixa. Medido: uma
    fonte de avg 18,7 fps saiu com avg 21,3 fps sem nenhum aviso.
    """
    try:
        fixa = float(str(fps).replace(",", "."))
        media = float(str(average_rate).replace(",", "."))
    except (TypeError, ValueError):
        return None
    if fixa <= 0 or media <= 0:
        return None
    if abs(fixa - media) / fixa <= 0.02:
        return None
    return (
        f"Fonte com taxa de quadros variável ({fps} fps médios, {average_rate} tbr nominais): "
        "a saída reencodada sai em taxa fixa. Para preservar a taxa original, use o modo Sem Reencode."
    )


def color_depth_warning(pixel_format: str) -> str | None:
    """Aviso quando a fonte tem mais de 8 bits por componente.

    Reencodar 10/12 bits (yuv420p10le, p010le, …) para yuv420p reduz a
    profundidade de cor — e sem aviso isso acontece em SILÊNCIO. O padrão desta
    rodada é avisar (bloquear fica para quando houver suporte real a 10 bits).
    """
    formato = (pixel_format or "").lower()
    if not formato:
        return None
    marcadores = ("10le", "10be", "12le", "12be", "16le", "16be", "p010", "p016",
                  "y210", "y410", "x2rgb10", "rgb48", "rgba64")
    if any(marcador in formato for marcador in marcadores):
        return (
            f"Fonte em {pixel_format}: o reencode grava em 8 bits (yuv420p) e a "
            "profundidade de cor será reduzida — o modo Sem Reencode preserva o original."
        )
    return None
