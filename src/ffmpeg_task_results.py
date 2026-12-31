"""Acompanhamento de tarefas FFmpeg e cartões de resultado na interface Tk."""
import os
import threading
import webbrowser
from pathlib import Path
from tkinter import BOTTOM, END, StringVar, X, messagebox, ttk

from log_formatting import FFMPEG_COMMAND_BLOCK_TAG, format_ffmpeg_commands_for_log


FFMPEG_SIDEBAR_WIDTH = 252


class FfmpegTaskTracker:
    """Versão Tk do rastreador de etapas usado pelas ferramentas FFmpeg do Android."""

    def __init__(self, app: "SigApp", tasks: list[str]):
        self.app = app
        self.tasks: dict[str, dict[str, object]] = {task: {"progress": 0, "state": "pending", "detail": ""} for task in tasks}
        self.commands: list[tuple[list[object], bool]] = []
        self.command_states: list[str | None] = []
        self.live_status = ""
        self.success_message = ""
        self.error_message = ""
        self._lock = threading.Lock()
        self._scheduled = False
        self._render_later()

    def start(self, label: str, progress: int = 0, detail: str = ""):
        with self._lock:
            item = self.tasks.setdefault(label, {"progress": 0, "state": "pending", "detail": ""})
            if item["state"] != "completed":
                item.update(progress=max(0, min(100, progress)), state="running", detail=detail)
        self._render_later()

    def append(self, labels: list[str]):
        with self._lock:
            for label in labels:
                self.tasks.setdefault(label, {"progress": 0, "state": "pending", "detail": ""})
        self._render_later()

    def fail_task(self, label: str, detail: str):
        with self._lock:
            item = self.tasks.setdefault(label, {"progress": 0, "state": "pending", "detail": ""})
            item.update(state="failed", detail=detail)
        self._render_later()

    def complete(self, label: str):
        with self._lock:
            item = self.tasks.setdefault(label, {"progress": 0, "state": "pending", "detail": ""})
            item.update(progress=100, state="completed", detail="")
        self._render_later()

    def live(self, text: str):
        with self._lock:
            self.live_status = text
        self._render_later()

    def success(self, text: str):
        with self._lock:
            for item in self.tasks.values():
                item.update(progress=100, state="completed", detail="")
            self.live_status = ""
            self.success_message = text
        self._render_later()

    def fail(self, text: str):
        with self._lock:
            self.error_message = text
        self._render_later()

    def command(self, command: list[object], *, probe: bool = False, track_state: bool = False) -> int:
        """Mantem cada comando FFmpeg executado visivel durante os updates.

        Guarda o comando CRU (argumentos reais) para que a numeração
        input/output e o agrupamento de sondas sejam aplicados na renderização,
        quando a sequência completa já é conhecida."""
        with self._lock:
            idx = len(self.commands)
            self.commands.append((list(command), bool(probe)))
            self.command_states.append("running" if track_state else None)
        self._render_later()
        return idx

    def complete_command(self, index: int, succeeded: bool) -> None:
        """Marca um comando especifico (por indice) como concluído (verde) ou falho."""
        with self._lock:
            if 0 <= index < len(self.command_states) and self.command_states[index] == "running":
                self.command_states[index] = "done" if succeeded else "failed"
        self._render_later()

    def complete_last_command(self, succeeded: bool) -> None:
        """Marca o último comando rastreado como concluído (verde) ou falho."""
        with self._lock:
            for index in range(len(self.command_states) - 1, -1, -1):
                if self.command_states[index] == "running":
                    self.command_states[index] = "done" if succeeded else "failed"
                    break
        self._render_later()

    def _render_later(self):
        with self._lock:
            if self._scheduled:
                return
            self._scheduled = True
        try:
            self.app.root.after(100, self._render)
        except Exception:
            with self._lock:
                self._scheduled = False

    def _render(self):
        with self._lock:
            self._scheduled = False
            tasks = [(name, dict(data)) for name, data in self.tasks.items()]
            commands = list(self.commands)
            command_states = list(self.command_states)
            live, success, error = self.live_status, self.success_message, self.error_message
        box = self.app.activity_log
        if not box.winfo_exists():
            return
        box.configure(state="normal")
        box.delete("1.0", END)
        box.tag_configure("done", foreground="#16833a")
        box.tag_configure("active", foreground="#1d2b2a")
        box.tag_configure("pending", foreground="#667371")
        box.tag_configure("error", foreground="#b3261e")
        box.tag_configure(FFMPEG_COMMAND_BLOCK_TAG, foreground="#c99a2e")
        box.tag_configure("ffmpeg_command", foreground="#c99a2e")
        box.tag_configure("ffmpeg_command_done", foreground="#16833a")
        box.tag_configure("ffmpeg_command_failed", foreground="#b3261e")
        for name, item in tasks:
            state, progress, detail = item["state"], int(item["progress"]), str(item["detail"])
            if state == "completed":
                line, tag = f"{name} 100%\n", "done"
            elif state == "failed":
                line, tag = f"{name}: FALHOU ({detail})\n", "error"
            elif state == "running":
                suffix = f" ({detail})" if detail else ""
                line, tag = f"{name} - {progress}%{suffix}\n", "active"
            else:
                line, tag = f"{name}\n", "pending"
            box.insert(END, line, tag)
        if commands:
            block_tags = ("ffmpeg_command", FFMPEG_COMMAND_BLOCK_TAG)
            box.insert(END, "\nComandos FFmpeg:\n", block_tags)
            raw_commands = [command for command, _probe in commands]
            probe_flags = [probe for _command, probe in commands]
            rendered_entries = format_ffmpeg_commands_for_log(raw_commands, probe_flags)
            previous_probe = False
            for position, (rendered_command, probe) in enumerate(rendered_entries):
                # Linha em branco apenas para isolar comandos que ALTERAM
                # arquivos; sondas consecutivas ficam em um único bloco.
                if position and not (previous_probe and probe):
                    box.insert(END, "\n", block_tags)
                cmd_state = command_states[position] if position < len(command_states) else None
                if cmd_state == "done":
                    line_tags = (FFMPEG_COMMAND_BLOCK_TAG, "ffmpeg_command_done")
                elif cmd_state == "failed":
                    line_tags = (FFMPEG_COMMAND_BLOCK_TAG, "ffmpeg_command_failed")
                else:
                    line_tags = block_tags
                box.insert(END, f"$ {rendered_command}\n", line_tags)
                previous_probe = probe
        if live:
            box.insert(END, f"{live}\n", "active")
        if error:
            box.insert(END, f"\nErro: {error}\n", "error")
        elif success:
            box.insert(END, f"\nEstatísticas:\n{success}\n", "done")
        box.configure(state="disabled")


def _format_bytes_compact(size: int) -> str:
    value = max(0.0, float(size))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            return f"{value:.0f} {unit}" if unit in ("B", "KB") else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} GB"


_AUDIO_OUTPUT_EXTENSIONS = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wma"}


class ToolResultCard:
    """Quadro verde compacto de conclusão ancorado no bottom da lateral esquerda."""

    def __init__(
        self,
        panel: "FfmpegToolsPanel",
        sidebar: ttk.Frame,
        *,
        default_open_label: str = "Abrir arquivo",
        on_layout_change=None,
    ) -> None:
        self.panel = panel
        self.root = panel.root
        self.tk = panel.tk
        self.sidebar = sidebar
        self.default_open_label = default_open_label
        self._on_layout_change = on_layout_change
        self.last_output_path: Path | None = None
        self.last_stats_text = ""
        self.result_title_var = StringVar(master=self.root, value="")
        self.result_stats_var = StringVar(master=self.root, value="")

        self.result_pin = ttk.Frame(sidebar)
        slaves = sidebar.pack_slaves()
        if slaves:
            # Reserva espaço logo acima do rodapé de saída (slave 0), antes dos
            # controles do topo — evita que o quadro verde seja cortado em abas
            # com muitos controles na lateral (ex.: Juntar com Avançado aberto).
            self.result_pin.pack(side=BOTTOM, fill=X, after=slaves[0])
        else:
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
            wraplength=FFMPEG_SIDEBAR_WIDTH - 28,
        )
        self.result_stats_label.pack(fill=X, pady=(2, 3))
        res_actions = self.tk.Frame(self.result_card, background="#eef6f1")
        res_actions.pack(fill=X)
        res_actions.columnconfigure(0, weight=1, uniform="tool_res_btn")
        res_actions.columnconfigure(1, weight=1, uniform="tool_res_btn")
        self.open_output_file_button = ttk.Button(
            res_actions, text=default_open_label, command=self.open_last_output_file,
            style="Ffmpeg.Sidebar.TButton",
        )
        self.open_output_file_button.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.open_output_folder_button = ttk.Button(
            res_actions, text="Abrir pasta", command=self.open_last_output_folder,
            style="Ffmpeg.Sidebar.TButton",
        )
        self.open_output_folder_button.grid(row=0, column=1, sticky="ew")

    def clear(self) -> None:
        self.last_output_path = None
        self.last_stats_text = ""
        if self.result_card.winfo_manager():
            self.result_card.pack_forget()
        if self._on_layout_change is not None:
            self.root.after_idle(self._on_layout_change)

    def show_single(
        self,
        output_path: Path | None,
        stats_text: str,
        *,
        title: str | None = None,
        open_label: str | None = None,
    ) -> None:
        self.last_output_path = output_path
        self.last_stats_text = stats_text
        if title:
            self.result_title_var.set(title)
        elif output_path is not None:
            self.result_title_var.set(f"Concluído — {output_path.name}")
        else:
            self.result_title_var.set("Concluído")
        compact_lines = [ln for ln in stats_text.splitlines() if ln.strip()][:5]
        self.result_stats_var.set("\n".join(compact_lines))
        if output_path is not None:
            label = open_label or self.default_open_label
            self.open_output_file_button.configure(text=label)
            self.open_output_file_button.grid(row=0, column=0, sticky="ew", padx=(0, 3))
            self.open_output_folder_button.grid(row=0, column=1, columnspan=1, sticky="ew")
        else:
            self.open_output_file_button.grid_forget()
            self.open_output_folder_button.grid(row=0, column=0, columnspan=2, sticky="ew")
        if not self.result_card.winfo_manager():
            self.result_card.pack(fill=X, pady=(0, 4))
        if self._on_layout_change is not None:
            self.root.after_idle(self._on_layout_change)

    def show_batch(
        self,
        summary_text: str,
        last_output: Path | None = None,
        *,
        title: str = "Concluído — lote",
    ) -> None:
        self.last_output_path = last_output
        self.last_stats_text = summary_text
        self.result_title_var.set(title)
        compact_lines = [ln for ln in summary_text.splitlines() if ln.strip()][:5]
        self.result_stats_var.set("\n".join(compact_lines))
        self.open_output_file_button.grid_forget()
        self.open_output_folder_button.grid(row=0, column=0, columnspan=2, sticky="ew")
        if not self.result_card.winfo_manager():
            self.result_card.pack(fill=X, pady=(0, 4))
        if self._on_layout_change is not None:
            self.root.after_idle(self._on_layout_change)

    def open_last_output_file(self) -> None:
        path = self.last_output_path
        if path is None or not path.is_file():
            return
        try:
            if os.name == "nt":
                os.startfile(path)
            else:
                webbrowser.open(path.as_uri())
        except Exception as exc:
            messagebox.showerror("FFmpeg", f"Não foi possível abrir o arquivo:\n{exc}")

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
            messagebox.showerror("FFmpeg", f"Não foi possível abrir a pasta:\n{exc}")
