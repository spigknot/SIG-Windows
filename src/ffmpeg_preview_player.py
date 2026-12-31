"""Player MCI do Windows para prévias em uma superfície Tk."""
import ctypes
import os
from pathlib import Path
from tkinter import Canvas


class EmbeddedMediaPlayer:
    """Player MCI nativo do Windows, usado para prévias sem nova dependência externa."""

    def __init__(self):
        self.alias = "sig_ffmpeg_preview"
        self.opened = False

    def _send(self, command: str, result: bool = False) -> str:
        if os.name != "nt":
            return ""
        buffer = ctypes.create_unicode_buffer(256) if result else None
        code = ctypes.windll.winmm.mciSendStringW(command, buffer, len(buffer) if buffer else 0, 0)
        if code:
            return ""
        return buffer.value if buffer else "ok"

    def open(self, source: Path, canvas: Canvas) -> bool:
        self.close()
        if os.name != "nt":
            return False
        canvas.update_idletasks()
        filename = str(source.resolve()).replace('"', "'")
        if not self._send(f'open "{filename}" type mpegvideo alias {self.alias}'):
            return False
        self.opened = True
        self._send(f"set {self.alias} time format milliseconds")
        if not self._send(f"window {self.alias} handle {canvas.winfo_id()}"):
            self.close()
            return False
        self.resize(canvas)
        return True

    def resize(self, canvas: Canvas) -> None:
        if self.opened:
            self._send(f"put {self.alias} destination at 0 0 {max(1, canvas.winfo_width())} {max(1, canvas.winfo_height())}")

    def play(self, position_seconds: float) -> bool:
        return bool(self.opened and self._send(f"play {self.alias} from {max(0, int(position_seconds * 1000))}"))

    def pause(self) -> None:
        if self.opened:
            self._send(f"pause {self.alias}")

    def seek(self, position_seconds: float) -> None:
        if self.opened:
            self._send(f"seek {self.alias} to {max(0, int(position_seconds * 1000))}")

    def position(self) -> float:
        value = self._send(f"status {self.alias} position", result=True) if self.opened else ""
        try:
            return int(value) / 1000.0
        except ValueError:
            return 0.0

    def close(self) -> None:
        if self.opened:
            self._send(f"close {self.alias}")
        self.opened = False
