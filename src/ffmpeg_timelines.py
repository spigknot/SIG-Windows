"""Linhas do tempo de corte e inserção de áudio, suas coordenadas e ondas."""
import math
from tkinter import Canvas


def waveform_amplitudes(levels: tuple[float, ...], start: float, end: float, count: int) -> list[float]:
    """Picos por barra, preservando os transientes ao reduzir a resolução."""
    if not levels or count <= 0:
        return [0.0] * max(0, count)
    first = max(0.0, min(1.0, start)) * len(levels)
    last = max(first, min(1.0, end) * len(levels))
    values = []
    for index in range(count):
        left = min(len(levels) - 1, int(first + (last - first) * index / count))
        right = min(len(levels), max(left + 1, math.ceil(first + (last - first) * (index + 1) / count)))
        values.append(max(levels[left:right], default=0.0))
    return values


def _timeline_x_for(left, right, duration: float, seconds: float) -> float:
    """X do instante `seconds` entre `left`/`right` (borda esquerda sem duração)."""
    if duration <= 0:
        return float(left)
    return left + (right - left) * seconds / duration


def _timeline_time_for(left, right, duration: float, x: float) -> float:
    """Instante da coordenada `x`, preso ao intervalo da timeline."""
    if duration <= 0:
        return 0.0
    fraction = (x - left) / max(1.0, right - left)
    return max(0.0, min(duration, fraction * duration))


class RangeTimeline(Canvas):
    """Linha do tempo simples com playhead e marcadores de início/fim arrastáveis."""

    def __init__(self, parent, on_change, select_range: bool = True, **kwargs):
        super().__init__(parent, height=52, highlightthickness=0, background="#ffffff", **kwargs)
        self.duration = 0.0
        self.start = 0.0
        self.end = 0.0
        self.position = 0.0
        self.on_change = on_change
        self.select_range = select_range
        self.transition_points: tuple[float, ...] = ()
        self.transition_label = ""
        self.drag_target: str | None = None
        self.bind("<Configure>", lambda _event: self.draw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.draw()

    def set_media(self, duration: float) -> None:
        self.duration = max(0.0, duration)
        self.start = 0.0
        self.end = self.duration
        self.position = 0.0
        self.transition_points = ()
        self.transition_label = ""
        self.draw()

    def set_range(self, start: float, end: float) -> None:
        if self.duration <= 0:
            return
        self.start = max(0.0, min(start, self.duration))
        self.end = max(self.start, min(end, self.duration))
        # A cabeça de reprodução vive DENTRO do trecho marcado: se os marcadores
        # se moveram por cima dela, ela vai junto.
        self.position = min(max(self.position, self.start), self.end)
        self.draw()

    def set_position(self, position: float) -> None:
        """Posição da cabeça de reprodução, sempre entre os marcadores verde e vermelho."""
        if self.duration <= 0:
            self.position = 0.0
        else:
            self.position = min(max(self.start, min(position, self.duration)), self.end)
        self.draw()

    def set_transition_points(self, points: tuple[float, ...], label: str = "") -> None:
        points = tuple(point for point in points if math.isfinite(point) and 0 < point < self.duration)
        if points != self.transition_points or label != self.transition_label:
            self.transition_points = points
            self.transition_label = label
            self.draw()

    def _left(self) -> int:
        return 18

    def _right(self) -> int:
        return max(self._left() + 1, self.winfo_width() - 18)

    def _x_for(self, seconds: float) -> float:
        return _timeline_x_for(self._left(), self._right(), self.duration, seconds)

    def _time_for(self, x: float) -> float:
        return _timeline_time_for(self._left(), self._right(), self.duration, x)

    def draw(self) -> None:
        self.delete("all")
        left, right, center = self._left(), self._right(), 27
        self.create_line(left, center, right, center, fill="#c8d0cd", width=6, capstyle="round")
        if self.duration <= 0:
            return
        start_x, end_x, position_x = self._x_for(self.start), self._x_for(self.end), self._x_for(self.position)
        self.create_line(start_x, center, end_x, center, fill="#4b9d79", width=6, capstyle="round")
        # Os dois triângulos apontam PARA A BARRA (o de início para baixo, o de
        # fim para cima): a ponta marca exatamente o tempo na régua.
        if self.select_range:
            self.create_polygon(start_x, 19, start_x - 7, 8, start_x + 7, 8, fill="#2e7d5a", outline="")
            self.create_polygon(end_x, 35, end_x - 7, 46, end_x + 7, 46, fill="#c64a42", outline="")
        for seconds in self.transition_points:
            x = self._x_for(seconds)
            self.create_line(x, 17, x, center + 7, fill="#b1842d", width=2, tags="transition_marker")
            self.create_polygon(x, 7, x + 5, 12, x, 17, x - 5, 12,
                                fill="#e5b747", outline="#9b7426", tags="transition_marker")
        self.create_line(position_x, 7, position_x, 47, fill="#243230", width=2)
        self.create_text(left, 48, text="0:00", anchor="w", fill="#667371", font=("Consolas", 8))
        self.create_text(right, 48, text=self._format_time(self.duration), anchor="e", fill="#667371", font=("Consolas", 8))

    def _press(self, event) -> None:
        if self.duration <= 0:
            return
        # Os triângulos são os únicos pontos que movem o recorte. Um clique
        # normal na faixa sempre reposiciona a cabeça de reprodução.
        marker_radius = 9
        if self.select_range and event.y <= 23 and abs(self._x_for(self.start) - event.x) <= marker_radius:
            self.drag_target = "start"
        elif self.select_range and event.y >= 31 and abs(self._x_for(self.end) - event.x) <= marker_radius:
            self.drag_target = "end"
        else:
            self.drag_target = "position"
        self._apply_drag(event.x)

    def _drag(self, event) -> None:
        if self.drag_target:
            self._apply_drag(event.x)

    def _release(self, _event) -> None:
        self.drag_target = None

    def _apply_drag(self, x: float) -> None:
        value = self._time_for(x)
        if self.drag_target == "start":
            self.start = min(value, max(0.0, self.end - 0.01))
            value = self.start
        elif self.drag_target == "end":
            self.end = max(value, min(self.duration, self.start + 0.01))
            value = self.end
        else:
            # A cabeça de reprodução não passa dos marcadores verde e vermelho.
            self.position = min(max(value, self.start), self.end)
            value = self.position
        self.draw()
        self.on_change(self.drag_target or "position", value)

    @staticmethod
    def _format_time(value: float) -> str:
        total = max(0, int(value))
        return f"{total // 60}:{total % 60:02d}"


class InsertAudioTimeline(Canvas):
    """Timeline da inserção, dividida em ondas do áudio principal e inserido."""

    def __init__(self, parent, on_seek, on_insert=None, **kwargs):
        super().__init__(parent, height=96, highlightthickness=0, background="#ffffff", **kwargs)
        self.on_seek = on_seek
        self.on_insert = on_insert
        self.main_name = ""
        self.inserted_name = ""
        self.main_levels: tuple[float, ...] = ()
        self.inserted_levels: tuple[float, ...] = ()
        self.main_duration = 0.0
        self.inserted_duration = 0.0
        self.insertion = 0.0
        self.position = 0.0
        self.dragging = False
        self.drag_target = "position"
        self.bind("<Configure>", lambda _event: self.draw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.draw()

    @property
    def duration(self) -> float:
        return max(0.0, self.main_duration + self.inserted_duration)

    def configure_media(self, main_name: str, main_duration: float, inserted_name: str = "", inserted_duration: float = 0.0, insertion: float = 0.0) -> None:
        self.main_name = main_name
        self.inserted_name = inserted_name
        self.main_duration = max(0.0, main_duration)
        self.inserted_duration = max(0.0, inserted_duration)
        self.insertion = max(0.0, min(insertion, self.main_duration))
        self.position = max(0.0, min(self.position, self.duration))
        self.draw()

    def set_position(self, position: float) -> None:
        self.position = max(0.0, min(position, self.duration))
        self.draw()

    def composite_to_main(self, position: float) -> float:
        if self.inserted_duration <= 0:
            return max(0.0, min(position, self.main_duration))
        if position < self.insertion:
            return max(0.0, min(position, self.main_duration))
        if position < self.insertion + self.inserted_duration:
            return self.insertion
        return max(0.0, min(position - self.inserted_duration, self.main_duration))

    def _left(self) -> float:
        return 16.0

    def _right(self) -> float:
        return max(self._left() + 1.0, float(self.winfo_width() - 16))

    def _x_for(self, seconds: float) -> float:
        return _timeline_x_for(self._left(), self._right(), self.duration, seconds)

    def _time_for(self, x: float) -> float:
        return _timeline_time_for(self._left(), self._right(), self.duration, x)

    def draw(self) -> None:
        self.delete("all")
        left, right = self._left(), self._right()
        top, bottom = 12.0, max(30.0, float(self.winfo_height() - 24))
        self.create_rectangle(left, top, right, bottom, outline="#aebbb7", width=1)
        if self.duration <= 0:
            self.create_text(self.winfo_width() / 2, (top + bottom) / 2, text="Selecione o áudio principal", fill="#667371", font=("Segoe UI", 9))
            return
        first_end = self._x_for(self.insertion)
        inserted_end = self._x_for(self.insertion + self.inserted_duration)
        split = self.insertion / self.main_duration if self.main_duration > 0 else 0.0
        self._draw_wave(left, first_end if self.inserted_duration else right, top + 4, bottom - 4,
                        "#5edaf2", self.main_levels, 0.0, split if self.inserted_duration else 1.0)
        if self.inserted_duration > 0:
            self._draw_wave(first_end, inserted_end, top + 4, bottom - 4, "#ffc24a", self.inserted_levels)
            self._draw_wave(inserted_end, right, top + 4, bottom - 4, "#5edaf2", self.main_levels, split, 1.0)
            self.create_line(first_end, top, first_end, bottom, fill="#596966", width=1)
            self.create_line(inserted_end, top, inserted_end, bottom, fill="#596966", width=1)
            self.create_polygon(
                first_end, bottom + 3, first_end - 6, bottom + 11, first_end + 6, bottom + 11,
                fill="#7a4fb5", outline="",
            )
        marker = self._x_for(self.position)
        self.create_line(marker, top - 3, marker, bottom + 3, fill="#e0a72e", width=2)
        self.create_polygon(marker, top - 3, marker - 5, top - 10, marker + 5, top - 10, fill="#e0a72e", outline="")
        self.create_text(left, bottom + 12, text="0:00.000", anchor="w", fill="#667371", font=("Consolas", 8))
        self.create_text(right, bottom + 12, text=self._format_time(self.duration), anchor="e", fill="#667371", font=("Consolas", 8))
        if self.inserted_duration > 0:
            self.create_text((first_end + inserted_end) / 2, top + 2, text="áudio inserido", anchor="s", fill="#9a741f", font=("Segoe UI", 8))

    def _draw_wave(self, left: float, right: float, top: float, bottom: float, color: str,
                   levels: tuple[float, ...], start: float = 0.0, end: float = 1.0) -> None:
        if right - left < 2:
            return
        center = (top + bottom) / 2
        count = max(2, int((right - left) / 4))
        gap = (right - left) / count
        for index, peak in enumerate(waveform_amplitudes(levels, start, end, count)):
            amplitude = max(1.0, (bottom - top) * 0.43 * math.sqrt(peak))
            x = left + gap * (index + 0.5)
            self.create_line(x, center - amplitude, x, center + amplitude, fill=color, width=2)

    @staticmethod
    def _format_time(value: float) -> str:
        milliseconds = max(0, int(value * 1000))
        total, millis = divmod(milliseconds, 1000)
        return f"{total // 60}:{total % 60:02d}.{millis:03d}"

    def _press(self, event) -> None:
        if self.duration <= 0:
            return
        self.dragging = True
        insertion_x = self._x_for(self.insertion)
        self.drag_target = "insertion" if self.inserted_duration > 0 and abs(event.x - insertion_x) <= 10 else "position"
        self._apply_position(event.x)

    def _drag(self, event) -> None:
        if self.dragging:
            self._apply_position(event.x)

    def _release(self, _event) -> None:
        self.dragging = False
        self.drag_target = "position"

    def _apply_position(self, x: float) -> None:
        value = self._time_for(x)
        if self.drag_target == "insertion":
            self.insertion = max(0.0, min(value, self.main_duration))
            self.position = self.insertion
        else:
            self.position = value
        self.draw()
        if self.drag_target == "insertion" and self.on_insert:
            self.on_insert(self.insertion)
        else:
            self.on_seek(self.position)
