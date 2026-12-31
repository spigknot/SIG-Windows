"""Verificação, progresso e instalação de atualizações. Mensagens tratadas na thread Tk."""
import time
from pathlib import Path
from tkinter import messagebox


def update_available_sync(self, message):
    state = dict(message[1])
    self.available_update_sync = state
    self.update_button_var.set("Atualizar")
    self.update_button.configure(state="normal")
    if not self.update_button.winfo_ismapped():
        # Use the existing top padding and tab-bar gap. A placed
        # widget does not resize the packed rows below it.
        self.update_button.place(
            relx=1.0, x=-18, y=0, anchor="ne"
        )
        # The tab bar is created after this button and may
        # overlap it at higher DPI scales. Keep the button in
        # the reserved header area and above that sibling.
        self.update_button.tkraise()
    self._finish_activity_step(
        "update:check",
        time.perf_counter() - getattr(self, "_update_check_started", time.perf_counter()),
        suffix="- Encontrada!",
        tag="activity_step_warning",
    )
    count = len(state["download"])
    size = sum(int(state["files"][path]["size"]) for path in state["download"])
    self._append_activity_log(
        f"Nova versão {state['version']}: {count} arquivo(s) para baixar "
        f"({self._format_size(size)}), {len(state['remove'])} para remover.",
        "warning",
    )


def update_sync_file_progress(self, message):
    path, downloaded, total = message[1], int(message[2]), int(message[3])
    if total and total > 0:
        percent = min(100, round(downloaded * 100 / total))
        display = f"{percent}%"
    else:
        display = self._format_size(downloaded)
    self._render_sync_file_line(path, display, None)


def update_sync_file_done(self, message):
    self._render_sync_file_line(str(message[1]), "100%", "vad_total")


def update_not_found(self, message):
    self._finish_activity_step(
        "update:check",
        time.perf_counter() - getattr(self, "_update_check_started", time.perf_counter()),
        suffix="- Não tem!",
    )


def update_check_error(self, message):
    detail = str(message[1])
    self._finish_activity_step(
        "update:check",
        time.perf_counter() - getattr(self, "_update_check_started", time.perf_counter()),
        error=detail,
    )


def update_progress(self, message):
    self.update_button_var.set(message[1])


def update_error(self, message):
    self.update_installing = False
    self.update_button.configure(state="normal")
    self.update_button_var.set("Atualização disponível")
    detail = str(message[1])
    self._append_activity_log(f"Falha ao atualizar: {detail}", "warning")
    messagebox.showerror("Atualização do SIG", f"Não foi possível atualizar:\n{detail}")


def update_ready(self, message):
    self.update_button_var.set("Reiniciando...")
    self._launch_prepared_update(Path(message[1]), str(message[2]))


def update_ready_sync(self, message):
    self.update_button_var.set("Reiniciando...")
    count_done = len([
        p for p in self.available_update_sync.get("download", [])
        if p not in self._sync_file_marks
    ]) if self.available_update_sync else 0
    total_count = len(self.available_update_sync.get("download", [])) if self.available_update_sync else 0
    self._append_activity_log(
        f"Download concluído: {count_done}/{total_count} arquivo(s) baixados.",
        "vad_total",
    )
    self._launch_sync_update(
        Path(message[1]), Path(message[2]), str(message[3])
    )
