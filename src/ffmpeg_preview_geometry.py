"""Geometria da prévia FFmpeg: palco, zoom, coordenadas e recorte sem Tk."""
from dataclasses import dataclass

# Zoom: 1.0 = o vídeo INTEIRO no palco (não tem zoom out além disso) e até 5x
# para aproximar detalhes.
PREVIEW_ZOOM_MIN = 1.0
PREVIEW_ZOOM_MAX = 5.0
PREVIEW_ZOOM_STEP = 1.25
PREVIEW_SELECTION_MIN_SIZE = 8
PREVIEW_SELECTION_HANDLE = 7
PREVIEW_STAGE_MIN_WIDTH = 240
PREVIEW_STAGE_MIN_HEIGHT = 135
PREVIEW_STAGE_MAX_HEIGHT = 760
# O decoder e o cache de quadros ficam limitados mesmo com fontes 4K/8K.
# A imagem enviada ao Tk contém apenas a área visível, inclusive durante o zoom.
PREVIEW_RENDER_MAX_PIXELS = 1600 * 900
# Limite da imagem exibida (zoom): evita PhotoImage gigante na memória.
PREVIEW_DISPLAY_MAX_PIXELS = 2600 * 1500


@dataclass
class PreviewViewport:
    """Zoom e deslocamento de um palco de prévia (um por ferramenta)."""

    zoom: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    media_width: int = 0
    media_height: int = 0
    stage_width: int = 0
    stage_height: int = 0
    drag_origin: tuple[int, int] | None = None
    drag_offsets: tuple[float, float] = (0.0, 0.0)


def preview_aspect(media_width: int, media_height: int) -> float:
    """Proporção exibida da mídia (16:9 quando as dimensões não são conhecidas)."""
    if media_width > 0 and media_height > 0:
        return media_width / media_height
    return 16.0 / 9.0


def preview_stage_size(
    available_width: float,
    available_height: float,
    media_width: int,
    media_height: int,
) -> tuple[int, int]:
    """Maior palco com a proporção da mídia que cabe no espaço disponível.

    Ele encosta em pelo menos um dos limites (largura ou altura): é isso que faz
    o vídeo preencher todo o espaço sem barras sobrando e sem distorcer. Os
    mínimos utilizáveis (PREVIEW_STAGE_MIN_*) vencem a caixa — numa janela
    pequena o palco mantém o tamanho mínimo e a aba rola.
    """
    aspect = preview_aspect(media_width, media_height)
    width = max(PREVIEW_STAGE_MIN_WIDTH, int(available_width))
    height = width / aspect
    limit = max(PREVIEW_STAGE_MIN_HEIGHT, int(available_height))
    if height > limit:
        height = limit
        width = height * aspect
    if width < PREVIEW_STAGE_MIN_WIDTH:
        width = PREVIEW_STAGE_MIN_WIDTH
        height = width / aspect
    if height < PREVIEW_STAGE_MIN_HEIGHT:
        height = PREVIEW_STAGE_MIN_HEIGHT
        width = height * aspect
    return max(4, int(round(width))), max(4, int(round(height)))


def preview_zoom_clamped(zoom: float) -> float:
    return max(PREVIEW_ZOOM_MIN, min(PREVIEW_ZOOM_MAX, float(zoom)))


def preview_drawn_size(stage_width: int, stage_height: int, zoom: float) -> tuple[int, int, float]:
    """Tamanho desenhado do quadro (par) e zoom efetivo, limitado pelo orçamento."""
    stage_width = max(2, int(stage_width))
    stage_height = max(2, int(stage_height))
    budget = (PREVIEW_DISPLAY_MAX_PIXELS / max(1, stage_width * stage_height)) ** 0.5
    effective = min(preview_zoom_clamped(zoom), max(PREVIEW_ZOOM_MIN, budget))
    width = max(2, int(round(stage_width * effective)))
    height = max(2, int(round(stage_height * effective)))
    # O scale/pad do FFmpeg exige dimensões pares.
    return width - width % 2, height - height % 2, effective


def preview_render_size(
    drawn_width: int,
    drawn_height: int,
    media_width: int,
    media_height: int,
) -> tuple[int, int]:
    """Resolução que o pipeline de quadros produz: no máximo a nativa e o orçamento."""
    width = max(2, int(drawn_width))
    height = max(2, int(drawn_height))
    scale = 1.0
    if media_width > 0:
        scale = min(scale, media_width / width)
    pixels = width * height
    if pixels > PREVIEW_RENDER_MAX_PIXELS:
        scale = min(scale, (PREVIEW_RENDER_MAX_PIXELS / pixels) ** 0.5)
    width = max(2, int(round(width * scale)))
    height = max(2, int(round(height * scale)))
    return width - width % 2, height - height % 2


def preview_clamped_offset(stage: int, drawn: int, offset: float) -> float:
    """Deslocamento válido: nunca deixa aparecer fundo no palco enquanto ampliado."""
    if drawn <= stage:
        return 0.0
    return float(min(0, max(int(stage) - int(drawn), int(round(offset)))))


def preview_view_rect(
    stage_width: int,
    stage_height: int,
    drawn_width: int,
    drawn_height: int,
    offset_x: float,
    offset_y: float,
) -> tuple[int, int]:
    """Canto superior esquerdo do quadro no palco (centralizado quando menor)."""
    if drawn_width <= stage_width:
        x = (int(stage_width) - int(drawn_width)) // 2
    else:
        x = int(preview_clamped_offset(stage_width, drawn_width, offset_x))
    if drawn_height <= stage_height:
        y = (int(stage_height) - int(drawn_height)) // 2
    else:
        y = int(preview_clamped_offset(stage_height, drawn_height, offset_y))
    return x, y


def preview_zoom_offsets(
    stage_width: int,
    stage_height: int,
    drawn_width: int,
    drawn_height: int,
    offset_x: float,
    offset_y: float,
    zoomed_width: int,
    zoomed_height: int,
    cursor_x: float,
    cursor_y: float,
) -> tuple[float, float]:
    """Deslocamentos que mantêm sob o cursor o mesmo ponto da imagem."""
    origin_x, origin_y = preview_view_rect(
        stage_width, stage_height, drawn_width, drawn_height, offset_x, offset_y
    )
    ratio_x = (cursor_x - origin_x) / max(1, drawn_width)
    ratio_y = (cursor_y - origin_y) / max(1, drawn_height)
    return cursor_x - ratio_x * zoomed_width, cursor_y - ratio_y * zoomed_height


@dataclass
class PreviewSelection:
    """Área escolhida pelo usuário, em FRAÇÕES (0..1) do quadro.

    Guardar em frações faz a seleção sobreviver ao zoom, ao arrasto e ao
    redimensionamento da janela: ela continua exatamente sobre os mesmos pixels.
    """

    left: float
    top: float
    right: float
    bottom: float

    @property
    def width(self) -> float:
        return max(0.0, self.right - self.left)

    @property
    def height(self) -> float:
        return max(0.0, self.bottom - self.top)

    def to_view(self, drawn_width: int, drawn_height: int, origin_x: float, origin_y: float) -> tuple[float, float, float, float]:
        """Retângulo na tela (view) sobre o quadro desenhado, que já inclui o zoom."""
        escala_x = max(1, int(drawn_width))
        escala_y = max(1, int(drawn_height))
        return (
            self.left * escala_x + origin_x,
            self.top * escala_y + origin_y,
            self.right * escala_x + origin_x,
            self.bottom * escala_y + origin_y,
        )


def preview_fraction_from_view(
    x: float,
    y: float,
    drawn_width: int,
    drawn_height: int,
    origin_x: float,
    origin_y: float,
) -> tuple[float, float]:
    """Fração (0..1) do quadro para um ponto da tela, limitada ao vídeo.

    O tamanho recebido é o do quadro DESENHADO (que já inclui o zoom): assim o
    desenho e o recorte em pixels usam exatamente o mesmo referencial.
    """
    escala_x = max(1, int(drawn_width))
    escala_y = max(1, int(drawn_height))
    fracao_x = (x - origin_x) / escala_x
    fracao_y = (y - origin_y) / escala_y
    return min(1.0, max(0.0, fracao_x)), min(1.0, max(0.0, fracao_y))


def selection_from_drag(
    start: tuple[float, float],
    end: tuple[float, float],
    minimum_fraction_x: float,
    minimum_fraction_y: float,
) -> PreviewSelection | None:
    """Seleção a partir de dois cantos (frações) — None quando é pequena demais."""
    left, right = sorted((start[0], end[0]))
    top, bottom = sorted((start[1], end[1]))
    left = min(1.0, max(0.0, left))
    top = min(1.0, max(0.0, top))
    right = min(1.0, max(0.0, right))
    bottom = min(1.0, max(0.0, bottom))
    if right - left < minimum_fraction_x or bottom - top < minimum_fraction_y:
        return None
    return PreviewSelection(left, top, right, bottom)


def selection_handle_at(rect: tuple[float, float, float, float], x: float, y: float, tolerance: int = PREVIEW_SELECTION_HANDLE) -> str | None:
    """Handle sob o ponteiro (coords de tela): n/s/e/w/cantos, 'move' ou None."""
    left, top, right, bottom = rect
    nos_x = (abs(x - left) <= tolerance, abs(x - right) <= tolerance)
    nos_y = (abs(y - top) <= tolerance, abs(y - bottom) <= tolerance)
    dentro_x = left - tolerance <= x <= right + tolerance
    dentro_y = top - tolerance <= y <= bottom + tolerance
    if not (dentro_x and dentro_y):
        return None
    if nos_x[0] and nos_y[0]:
        return "nw"
    if nos_x[1] and nos_y[0]:
        return "ne"
    if nos_x[0] and nos_y[1]:
        return "sw"
    if nos_x[1] and nos_y[1]:
        return "se"
    if nos_y[0]:
        return "n"
    if nos_y[1]:
        return "s"
    if nos_x[0]:
        return "w"
    if nos_x[1]:
        return "e"
    if left <= x <= right and top <= y <= bottom:
        return "move"
    return None


def selection_resized(
    selection: PreviewSelection,
    handle: str,
    fracao_x: float,
    fracao_y: float,
    minimum_fraction_x: float,
    minimum_fraction_y: float,
) -> PreviewSelection:
    """Novo retângulo ao arrastar um lado/canto (respeita tamanho mínimo e limites)."""
    left, top, right, bottom = selection.left, selection.top, selection.right, selection.bottom
    fracao_x = min(1.0, max(0.0, fracao_x))
    fracao_y = min(1.0, max(0.0, fracao_y))
    if "w" in handle:
        left = min(fracao_x, right - minimum_fraction_x)
    if "e" in handle:
        right = max(fracao_x, left + minimum_fraction_x)
    if "n" in handle:
        top = min(fracao_y, bottom - minimum_fraction_y)
    if "s" in handle:
        bottom = max(fracao_y, top + minimum_fraction_y)
    return PreviewSelection(
        min(1.0, max(0.0, left)),
        min(1.0, max(0.0, top)),
        min(1.0, max(0.0, right)),
        min(1.0, max(0.0, bottom)),
    )


def selection_moved(
    selection: PreviewSelection,
    delta_x: float,
    delta_y: float,
) -> PreviewSelection:
    """Move a seleção sem deixá-la sair do quadro."""
    largura, altura = selection.width, selection.height
    left = min(max(0.0, selection.left + delta_x), 1.0 - largura)
    top = min(max(0.0, selection.top + delta_y), 1.0 - altura)
    return PreviewSelection(left, top, left + largura, top + altura)


def selection_crop_pixels(
    selection: PreviewSelection,
    video_width: int,
    video_height: int,
) -> tuple[int, int, int, int] | None:
    """(x, y, largura, altura) em PIXELS do vídeo, par e dentro do quadro.

    O FFmpeg (e o yuv420p) trabalham melhor com valores pares; o mínimo é 2x2.
    """
    if video_width <= 0 or video_height <= 0:
        return None
    if selection.width <= 0 or selection.height <= 0:
        return None
    x0 = int(round(selection.left * video_width))
    y0 = int(round(selection.top * video_height))
    x1 = int(round(selection.right * video_width))
    y1 = int(round(selection.bottom * video_height))
    x0 = min(max(0, x0), max(0, video_width - 2))
    y0 = min(max(0, y0), max(0, video_height - 2))
    x1 = min(max(x0 + 2, x1), video_width)
    y1 = min(max(y0 + 2, y1), video_height)
    # A grade de croma (yuv420p) exige origem E tamanho PARES: com a origem
    # ímpar o FFmpeg entrega o retângulo deslocado um pixel (medido: pedir y=87
    # entregou a linha 86). Alinhar para BAIXO faz o filtro, o diálogo e o
    # rótulo anunciarem exatamente o retângulo que sai no arquivo.
    x0 -= x0 % 2
    y0 -= y0 % 2
    largura = (x1 - x0) - (x1 - x0) % 2
    altura = (y1 - y0) - (y1 - y0) % 2
    largura = max(2, largura)
    altura = max(2, altura)
    return x0, y0, largura, altura


def selection_crop_filter(crop: tuple[int, int, int, int]) -> str:
    """Filtro de recorte do FFmpeg para a seleção."""
    x, y, largura, altura = crop
    return f"crop={largura}:{altura}:{x}:{y}"


def selection_crop_label(crop: tuple[int, int, int, int]) -> str:
    """Texto do recorte EFETIVO (os mesmos números que o filtro aplica).

    Existe para o rótulo nunca divergir do que sai no arquivo: o retângulo já
    vem alinhado à grade par por selection_crop_pixels.
    """
    x, y, largura, altura = crop
    return f"{largura} x {altura} pixels a partir de ({x}, {y})"


def selection_filter_atoms(filters: str) -> list[str]:
    """Operações atômicas de giro/espelhamento na ordem em que são aplicadas."""
    atomos = []
    for parte in str(filters or "").split(","):
        parte = parte.strip()
        if parte in ("transpose=1", "transpose=2", "hflip", "vflip"):
            atomos.append(parte)
    return atomos


def selection_after_filter_atom(selection: PreviewSelection, atom: str) -> PreviewSelection:
    """Seleção reexpressa depois de UMA operação (em frações do quadro resultante).

    As operações suportadas (giro em múltiplos de 90° e espelhamentos) levam
    retângulos alinhados em retângulos alinhados — por isso a conta é exata.
    """
    left, top, right, bottom = selection.left, selection.top, selection.right, selection.bottom
    if atom == "hflip":
        return PreviewSelection(1.0 - right, top, 1.0 - left, bottom)
    if atom == "vflip":
        return PreviewSelection(left, 1.0 - bottom, right, 1.0 - top)
    if atom == "transpose=1":
        return PreviewSelection(1.0 - bottom, left, 1.0 - top, right)
    if atom == "transpose=2":
        return PreviewSelection(top, 1.0 - right, bottom, 1.0 - left)
    return selection


def selection_between_filters(
    selection: PreviewSelection,
    old_filters: str,
    new_filters: str,
) -> PreviewSelection:
    """Reexpressa a seleção quando o giro muda: ela continua sobre os MESMOS pixels.

    Desfaz o giro antigo (ordem inversa, operações invertidas) e aplica o novo —
    o resultado é a mesma região da imagem original na nova orientação exibida.
    """
    invertidos = {
        "hflip": "hflip",
        "vflip": "vflip",
        "transpose=1": "transpose=2",
        "transpose=2": "transpose=1",
    }
    atual = selection
    for atomo in reversed(selection_filter_atoms(old_filters)):
        atual = selection_after_filter_atom(atual, invertidos[atomo])
    for atomo in selection_filter_atoms(new_filters):
        atual = selection_after_filter_atom(atual, atomo)
    return atual
