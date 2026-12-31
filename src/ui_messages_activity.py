"""Atividade, andamento, resultados e término do lote. Mensagens tratadas na thread Tk."""
from pathlib import Path
from tkinter import messagebox


def job(self, message):
    path, status = message[1], message[2]
    item = self.tree_items.get(path)
    if item:
        values = list(self.tree.item(item, "values"))
        if len(values) >= 3:
            values[2] = status
            self.tree.item(item, values=values)


def tree_size(self, message):
    path, size_str = message[1], message[2]
    item = self.tree_items.get(path)
    if item:
        values = list(self.tree.item(item, "values"))
        if len(values) >= 2:
            values[1] = size_str
            self.tree.item(item, values=values)


def status(self, message):
    self.status_var.set(message[1])


def status_silent(self, message):
    self._set_activity_status(message[1], log=False)


def activity(self, message):
    tag = message[2] if len(message) > 2 else None
    self._append_activity_log(message[1], tag)


def params_block(self, message):
    self._append_params_block(
        message[1],
        message[2],
        message[3] if len(message) > 3 else "",
    )


def ffmpeg_command(self, message):
    self._append_activity_log(
        message[1],
        "ffmpeg_command",
        raw=True,
    )


def activity_line(self, message):
    key, text, tag = message[1], message[2], message[3] if len(message) > 3 else None
    self._update_activity_line(self._run_scoped_activity_key(key), text, tag)


def batch_error(self, message):
    label = message[1]
    item = message[2] if len(message) > 2 else ""
    self._register_batch_error(label, item)


def prep_count(self, message):
    kind_label = message[1]
    total = message[2] if len(message) > 2 else 0
    self._register_preparation(kind_label, total)


def partial_report_offer(self, message):
    # Aviso do relatório parcial (cancelamento): a decisão volta
    # para o worker pelo Event, que é quem escreve o HTML.
    decisao, pronto = message[1], message[2]
    try:
        decisao[0] = bool(
            messagebox.askyesno(
                "sig",
                "Cancelado.\n\nDeseja gerar um relatório parcial (tabela HTML) "
                "com o que já foi transcrito?",
            )
        )
    finally:
        pronto.set()


def activity_step_finish(self, message):
    key, elapsed = message[1], float(message[2])
    self._finish_activity_step(key, elapsed)
    if key == "live:ws_finalize":
        self.live_ws_finalize_pending = False


def progress(self, message):
    value = max(0, min(100, int(message[1])))
    self.progress_var.set(value)


def html_ready(self, message):
    self.last_html_path = Path(message[1])
    self._draw_save_button()


def history_saved(self, message):
    panel = getattr(self, "transcriptions_panel", None)
    frame = getattr(self, "files_transcriptions_frame", None)
    if panel is not None and frame is not None and frame.winfo_ismapped():
        # Chegar um lote novo não deve interromper uma leitura
        # nem desfazer os registros selecionados para junção.
        select_id = None if panel.records_tree.selection() else message[1]
        panel.refresh(select_id=select_id)


def show_folder(self, message):
    self._show_folder_button(visible=True)


def done(self, message):
    self.running = False
    self._set_controls_state("normal")
    self._convert_only_changed()
    self._draw_action_button()
    self._draw_save_button()
