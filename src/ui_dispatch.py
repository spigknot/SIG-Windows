"""Despacho síncrono da fila da interface. O orçamento e o agendamento ficam com o chamador."""
import tkinter as tk
import os
import time
import webbrowser
from pathlib import Path
from tkinter import messagebox

from PIL import Image, ImageTk

from imei_lookup import format_imei_model
from qualification import LIVE_QUALIFICATION_FIELD_IDS, format_occurrence_qualification, parse_qualification_json
from settings_store import save_settings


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


def settings_key(self, message):
    # Persistência pedida por um worker (ex.: vocabulary_id da
    # Alibaba criado no loop ao vivo): grava na UI thread, que é
    # quem mexe no settings.json.
    self.settings[message[1]] = message[2]
    self.settings = save_settings(self.settings)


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


def normal_record_done(self, message):
    self._draw_normal_live_mic_button()
    self._draw_live_pause_button()


def live_display(self, message):
    if len(message) > 2 and message[2] is not self.live_audio_session:
        return
    self.last_live_transcript_text = message[1]
    self.live_plain_transcript_text = message[1]
    self._set_live_text(message[1])


def live_timestamp_data(self, message):
    self._set_live_timestamp_data(message[1])


def live_payload(self, message):
    if len(message) > 4 and message[4] is not self.live_audio_session:
        return
    if len(message) <= 4 and self.live_refinement_available:
        self._invalidate_local_session()
    allow_timestamps = len(message) > 3 and bool(message[3])
    self._set_live_timestamp_payload(
        message[1], message[2], allow_timestamps
    )


def live_refinement_done(self, message):
    token, text, status = message[1:]
    if token is self.live_refinement_cancel and not token.is_set():
        if text:
            if not self.live_refined_text:
                self.live_original_plain_text = self.live_plain_transcript_text
                self.live_original_show_timestamps = self.live_timestamps_var.get()
            self.live_timestamps_var.set(False)
            self.live_refined_text = self.live_plain_transcript_text = text.strip()
            self._replace_live_text(self.live_refined_text)
        self._set_live_state("idle")
        self.status_var.set(status)


def live_display_2(self, message):
    if (len(message) > 2 and message[2] is not None
            and message[2] is not getattr(
                self, "live_secondary_session", None)):
        return
    self.last_live_transcript_text_2 = message[1]
    self._set_live_editor("transcript2", message[1])


def live_state(self, message):
    if len(message) > 2 and message[2] is not self.live_audio_session:
        return
    self._set_live_state(message[1])


def live_error(self, message):
    if len(message) > 2 and message[2] is not self.live_audio_session:
        return
    self.cancel_live_mic()
    self.status_var.set(message[1])


def local_text_model_changed(self, message):
    refresh = getattr(self, "_refresh_local_text_model_labels", None)
    if refresh:
        refresh()


def local_granite_model_changed(self, message):
    refresh = getattr(self, "_refresh_local_granite_model_labels", None)
    if refresh:
        refresh()


def assistant_text_partial(self, message):
    self._apply_assistant_text_partial(*message[1:])


def assistant_text_result(self, message):
    generation, target, task, text, elapsed = message[1:]
    if generation == self.assistant_generation:
        self._set_assistant_target_text(target, text)
        if target == "live":
            self._remember_live_assistant_result(task, 1, text)
        self.assistant_task_states[task] = "done"
        self.assistant_task_elapsed[task] = elapsed
        status_var = self._assistant_target_status(target)
        if task == "statement":
            status_var.set(f"Oitiva requisitada ({float(elapsed):.1f}s)")
            self._finish_activity_step(
                "assistant:statement",
                float(elapsed),
            )
            if target == "live":
                self._set_activity_status(
                    f"Oitiva requisitada ({float(elapsed):.1f}s)",
                    log=False,
                )
        else:
            status_var.set(f"Histórico requisitado ({float(elapsed):.1f}s)")
            self._finish_activity_step(
                "assistant:history",
                float(elapsed),
            )
            if target == "live":
                self._set_activity_status(
                    f"Histórico requisitado ({float(elapsed):.1f}s)",
                    log=False,
                )
            self._refresh_history_completion_status(target)
        self._render_assistant_progress()


def qualification_result(self, message):
    generation, raw_result, allowed_ids, elapsed = message[1:]
    if generation == self.assistant_generation:
        try:
            fields = parse_qualification_json(
                raw_result,
                allowed_ids,
                self.qualification_fields,
            )
            self.qualification_result_fields = fields
            self._refresh_qualification_output_from_fields()
            self._finish_activity_step("assistant:qualification", float(elapsed))
            self.qualification_status_var.set(
                f"Qualificação concluída em {float(elapsed):.1f}s."
            )
            self._set_activity_status(
                f"Qualificação requisitada ({float(elapsed):.1f}s)",
                log=False,
            )
        except Exception as exc:
            self._finish_activity_step(
                "assistant:qualification",
                float(elapsed),
                error=str(exc),
            )
            self.qualification_status_var.set(f"Resposta inválida: {exc}")
            self._set_activity_status(f"Qualificação ERRO ({float(elapsed):.1f}s): {exc}", log=False)


def qualification_error(self, message):
    generation, detail, elapsed = message[1:]
    if generation == self.assistant_generation:
        self._finish_activity_step(
            "assistant:qualification",
            float(elapsed),
            error=detail,
        )
        self.qualification_status_var.set(
            f"Falha após {float(elapsed):.1f}s: {detail}"
        )
        self._set_activity_status(f"Qualificação ERRO ({float(elapsed):.1f}s): {detail}", log=False)


def live_qualification_result(self, message):
    generation, raw_result, elapsed = message[1:]
    if generation == self.assistant_generation:
        generate_document = self.pending_occurrence_document_generation
        self.pending_occurrence_document_generation = False
        try:
            selected_fields = self._live_qualification_selected_ids()
            formatted = format_occurrence_qualification(
                raw_result,
                self.qualification_fields,
                selected_fields,
            )
            if not formatted:
                raise ValueError("a IA não devolveu informações utilizáveis")
            self.last_live_qualification_text = formatted
            self._set_live_editor(
                "qualification",
                formatted,
                qualification_organized=True,
            )
            # O texto atual veio de uma organização (tag usada
            # pelo 'Gerar documento'); guarda o JSON para o
            # filtro por checkboxes.
            self._last_live_qualification_fields = (
                parse_qualification_json(
                    raw_result,
                    list(LIVE_QUALIFICATION_FIELD_IDS),
                    self.qualification_fields,
                )
            )
            self._finish_activity_step("assistant:qualification", float(elapsed))
            self.live_assistant_status_var.set(
                f"Qualificação concluída em {float(elapsed):.1f}s."
            )
            self._set_activity_status(
                f"Qualificação requisitada ({float(elapsed):.1f}s)",
                log=False,
            )
            if generate_document:
                self.root.after_idle(
                    self._generate_occurrence_document_from_current_text
                )
        except Exception as exc:
            self._qualification_organized_at = None
            self._finish_activity_step(
                "assistant:qualification",
                float(elapsed),
                error=str(exc),
            )
            self.live_assistant_status_var.set(
                f"Resposta inválida após {float(elapsed):.1f}s: {exc}"
            )
            self._set_activity_status(f"Qualificação ERRO ({float(elapsed):.1f}s): {exc}", log=False)


def live_qualification_error(self, message):
    generation, detail, elapsed = message[1:]
    if generation == self.assistant_generation:
        self._qualification_organized_at = None
        self._finish_activity_step(
            "assistant:qualification",
            float(elapsed),
            error=detail,
        )
        self.pending_occurrence_document_generation = False
        self.live_assistant_status_var.set(
            f"Falha após {float(elapsed):.1f}s: {detail}"
        )
        self._set_activity_status(f"Qualificação ERRO ({float(elapsed):.1f}s): {detail}", log=False)


def document_clipboard_ready(self, message):
    _, elapsed = message[1:]
    self._set_document_copy_progress(False)
    self.live_document_copy_button.configure(state="normal")
    self._finish_activity_step("document:copy", float(elapsed))
    self.assistant_task_states["document_copy"] = "done"
    self.assistant_task_elapsed["document_copy"] = float(elapsed)
    self._render_assistant_progress()
    self._set_activity_status(f"Cópia requisitada ({float(elapsed):.1f}s)", log=False)


def document_clipboard_error(self, message):
    detail, elapsed = message[1:]
    self._set_document_copy_progress(False)
    self.live_document_copy_button.configure(state="normal")
    self._finish_activity_step("document:copy", float(elapsed), error=detail)
    self.assistant_task_states["document_copy"] = "error"
    self.assistant_task_elapsed["document_copy"] = float(elapsed)
    self._render_assistant_progress()
    self._set_activity_status(
        f"Cópia ERRO ({float(elapsed):.1f}s): {detail}",
        log=False,
    )
    messagebox.showerror(
        "Copiar documento",
        "Não consegui copiar mantendo a formatação do Word.\n\n"
        f"Detalhe: {detail}",
        parent=self.root,
    )


def document_preview_render_ready(self, message):
    generation, preview_path, image_path, pages, page_regions, open_after, elapsed = message[1:]
    if generation == self.document_preview_generation:
        preview_path = Path(preview_path)
        image_path = Path(image_path)
        self.last_generated_document_preview_path = preview_path
        self.last_generated_document_preview_image_path = image_path
        self.live_document_zoom_combo.configure(state="readonly")
        self._show_embedded_document_preview(
            image_path,
            int(pages),
            list(page_regions),
        )
        self._finish_activity_step("preview", float(elapsed))
        self._set_activity_status(f"Preview requisitado ({float(elapsed):.1f}s)", log=False)
        if open_after:
            try:
                preview_url = preview_path.resolve().as_uri() + "#zoom=100"
                opened = webbrowser.open_new(preview_url)
                if not opened and os.name == "nt":
                    os.startfile(preview_path)
            except Exception as exc:
                messagebox.showerror(
                    "Visualizar documento",
                    f"Não consegui abrir a visualização.\n\nDetalhe: {exc}",
                    parent=self.root,
                )


def document_preview_render_error(self, message):
    generation, detail, open_after, elapsed = message[1:]
    if generation == self.document_preview_generation:
        self._finish_activity_step("preview", float(elapsed), error=detail)
        self.live_document_zoom_combo.configure(state="disabled")
        self.document_preview_page_var.set("Prévia indisponível.")
        self._set_embedded_document_preview_message(
            "Não foi possível carregar a visualização."
        )
        self._set_activity_status(
            f"Preview ERRO ({float(elapsed):.1f}s): {detail}",
            log=False,
        )
        if open_after:
            messagebox.showerror(
                "Visualizar documento",
                f"Não consegui gerar a visualização.\n\nDetalhe: {detail}",
                parent=self.root,
            )


def document_save_ready(self, message):
    destination_path, elapsed = message[1:]
    self.live_document_save_button.configure(state="normal")
    destination_path = Path(destination_path)
    save_task = getattr(self, "_active_document_save_task", "document_save_docx")
    step_key = "document:save:docx" if save_task == "document_save_docx" else "document:save:pdf"
    self._finish_activity_step(step_key, float(elapsed))
    self.assistant_task_states[save_task] = "done"
    self.assistant_task_elapsed[save_task] = float(elapsed)
    self._render_assistant_progress()
    self._set_activity_status(f"Salvamento requisitado ({float(elapsed):.1f}s)", log=False)


def document_save_error(self, message):
    detail, elapsed = message[1:]
    self.live_document_save_button.configure(state="normal")
    save_task = getattr(self, "_active_document_save_task", "document_save_docx")
    step_key = "document:save:docx" if save_task == "document_save_docx" else "document:save:pdf"
    self._finish_activity_step(step_key, float(elapsed), error=detail)
    self.assistant_task_states[save_task] = "error"
    self.assistant_task_elapsed[save_task] = float(elapsed)
    self._render_assistant_progress()
    self._set_activity_status(
        f"Salvar ERRO ({float(elapsed):.1f}s): {detail}",
        log=False,
    )
    messagebox.showerror(
        "Salvar documento",
        f"Não consegui salvar o documento.\n\nDetalhe: {detail}",
        parent=self.root,
    )


def document_viewer_ready(self, message):
    viewer, canvas, image_path, page_regions = message[1:]
    if not viewer.winfo_exists():
        return
    try:
        with Image.open(image_path) as source:
            source_image = source.convert("RGB")
        photo = ImageTk.PhotoImage(source_image)
        source_image.close()
        canvas.delete("all")
        canvas.create_image(2, 2, image=photo, anchor="nw")
        canvas._viewer_photo = photo
        canvas.configure(
            scrollregion=(0, 0, photo.width() + 4, photo.height() + 4)
        )
        viewer.update_idletasks()
        first_page_height = (
            page_regions[0][1] - page_regions[0][0]
            if page_regions
            else photo.height()
        )
        screen_w = viewer.winfo_screenwidth()
        screen_h = viewer.winfo_screenheight()
        target_w = min(screen_w - 80, photo.width() + 34)
        target_h = min(screen_h - 120, first_page_height + 30)
        viewer.geometry(f"{max(320, target_w)}x{max(240, target_h)}")
    except Exception as exc:
        canvas.delete("all")
        canvas.create_text(
            300,
            230,
            text=f"Não foi possível abrir a visualização.\n{exc}",
            fill="#b3261e",
            width=420,
        )


def document_viewer_error(self, message):
    viewer, canvas, detail = message[1:]
    if viewer.winfo_exists():
        canvas.delete("all")
        canvas.create_text(
            300,
            230,
            text=f"Não foi possível gerar a visualização.\n\n{detail}",
            fill="#b3261e",
            width=420,
        )


def assistant_multi_text_result(self, message):
    generation, task, index, text, elapsed = message[1:]
    if generation == self.assistant_generation:
        editor = task if index == 1 else f"{task}2"
        self._set_live_editor(editor, text)
        self._remember_live_assistant_result(task, index, text)
        self.assistant_multi_results.add((task, index))
        self.assistant_multi_elapsed[(task, index)] = elapsed
        if (task, 1) in self.assistant_multi_results and (task, 2) in self.assistant_multi_results:
            self.assistant_task_states[task] = "done"
        self.assistant_task_elapsed[task] = elapsed
        task_label = "Histórico" if task == "history" else "Oitiva"
        self._finish_activity_step(
            f"assistant:{task}:{index}",
            float(elapsed),
        )
        self._set_activity_status(
            f"{task_label} {index} requisitado ({float(elapsed):.1f}s)",
            log=False,
        )
        self._render_assistant_progress()


def assistant_multi_error(self, message):
    generation, task, index, detail, elapsed = message[1:]
    if generation == self.assistant_generation:
        self.assistant_multi_errors[(task, index)] = detail
        task_label = "Histórico" if task == "history" else "Oitiva"
        self._finish_activity_step(
            f"assistant:{task}:{index}",
            float(elapsed),
            error=detail,
        )
        self._set_activity_status(
            f"{task_label} {index} ERRO ({float(elapsed):.1f}s): {detail}",
            log=False,
        )


def assistant_names_result(self, message):
    generation, target, names, elapsed = message[1:]
    if generation == self.assistant_generation:
        self._set_assistant_target_names(target, names)
        self.assistant_task_states["names"] = "done"
        self.assistant_task_elapsed["names"] = elapsed
        self._finish_activity_step("assistant:names", float(elapsed))
        if target == "live":
            self._set_activity_status(
                f"Partes requisitadas ({float(elapsed):.1f}s)",
                log=False,
            )
        self._refresh_history_completion_status(target)
        self._render_assistant_progress()


def assistant_task_error(self, message):
    generation, target, task, detail, elapsed = message[1:]
    if generation == self.assistant_generation:
        self.assistant_task_states[task] = "error"
        self.assistant_task_elapsed[task] = elapsed
        status_var = self._assistant_target_status(target)
        labels = {
            "history": "gerar o histórico",
            "names": "identificar as partes",
            "statement": "redigir a oitiva",
        }
        self._finish_activity_step(
            "assistant:names" if task == "names" else f"assistant:{task}",
            float(elapsed),
            error=detail,
        )
        status_var.set(f"Não consegui {labels[task]}: {detail}")
        self._render_assistant_progress()


def assistant_finished(self, message):
    generation = message[1]
    if generation == self.assistant_generation:
        if self.assistant_phase == "qualification":
            self.pending_occurrence_document_generation = False
        self.assistant_busy = False
        self.assistant_client = None
        self._set_assistant_buttons_state("normal")
        self._refresh_live_editors_state()
        self._refresh_qualification_editors_state()
        self._render_assistant_progress()


def imei_result(self, message):
    generation, imei, record = message[1:]
    if generation == self.imei_generation and imei == self.imei_last_processed:
        self.imei_model_var.set(format_imei_model(record))
        self.imei_status_var.set("")
        self.refresh_imei_history()


def imei_error(self, message):
    generation, imei, detail = message[1:]
    if generation == self.imei_generation and imei == self.imei_last_processed:
        self.imei_model_var.set(detail)
        self.imei_status_var.set("")


def qrcode_shortened(self, message):
    short = str(message[1])
    self._finish_activity_step(
        "qrcode:shorten",
        time.perf_counter()
        - getattr(self, "qrcode_shorten_started", time.perf_counter()),
    )
    self._complete_qrcode_shorten(short)


def qrcode_shorten_error(self, message):
    detail = str(message[1])
    self._finish_activity_step(
        "qrcode:shorten",
        time.perf_counter()
        - getattr(self, "qrcode_shorten_started", time.perf_counter()),
        error=detail,
    )
    self.qrcode_shorten_busy = False
    self.qrcode_shorten_request = None
    self.qrcode_generate_button.configure(state="normal")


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


def done(self, message):
    self.running = False
    self._set_controls_state("normal")
    self._convert_only_changed()
    self._draw_action_button()
    self._draw_save_button()


HANDLERS = {
    "job": job,
    "tree_size": tree_size,
    "status": status,
    "status_silent": status_silent,
    "activity": activity,
    "params_block": params_block,
    "settings_key": settings_key,
    "ffmpeg_command": ffmpeg_command,
    "activity_line": activity_line,
    "batch_error": batch_error,
    "prep_count": prep_count,
    "partial_report_offer": partial_report_offer,
    "activity_step_finish": activity_step_finish,
    "progress": progress,
    "html_ready": html_ready,
    "history_saved": history_saved,
    "normal_record_done": normal_record_done,
    "live_display": live_display,
    "live_timestamp_data": live_timestamp_data,
    "live_payload": live_payload,
    "live_refinement_done": live_refinement_done,
    "live_display_2": live_display_2,
    "live_state": live_state,
    "live_error": live_error,
    "local_text_model_changed": local_text_model_changed,
    "local_granite_model_changed": local_granite_model_changed,
    "assistant_text_partial": assistant_text_partial,
    "assistant_text_result": assistant_text_result,
    "qualification_result": qualification_result,
    "qualification_error": qualification_error,
    "live_qualification_result": live_qualification_result,
    "live_qualification_error": live_qualification_error,
    "document_clipboard_ready": document_clipboard_ready,
    "document_clipboard_error": document_clipboard_error,
    "document_preview_render_ready": document_preview_render_ready,
    "document_preview_render_error": document_preview_render_error,
    "document_save_ready": document_save_ready,
    "document_save_error": document_save_error,
    "document_viewer_ready": document_viewer_ready,
    "document_viewer_error": document_viewer_error,
    "assistant_multi_text_result": assistant_multi_text_result,
    "assistant_multi_error": assistant_multi_error,
    "assistant_names_result": assistant_names_result,
    "assistant_task_error": assistant_task_error,
    "assistant_finished": assistant_finished,
    "imei_result": imei_result,
    "imei_error": imei_error,
    "qrcode_shortened": qrcode_shortened,
    "qrcode_shorten_error": qrcode_shorten_error,
    "update_available_sync": update_available_sync,
    "update_sync_file_progress": update_sync_file_progress,
    "update_sync_file_done": update_sync_file_done,
    "update_not_found": update_not_found,
    "update_check_error": update_check_error,
    "update_progress": update_progress,
    "update_error": update_error,
    "update_ready": update_ready,
    "update_ready_sync": update_ready_sync,
    "done": done,
}


def dispatch_ui_messages(self, messages):
    for message in messages:
        if self._log_drain.get('collecting') and not (isinstance(message, tuple) and message[:1] == ('activity',)):
            try:
                self._flush_activity_runs()
            except tk.TclError as exc:
                self._report_callback_exception(type(exc), exc, exc.__traceback__)
        try:
            kind = message[0]
            # Uma linha viva ou um comando precisa enxergar todo o texto anterior.
            if kind == 'activity':
                self._log_drain['collecting'] = True
            handler = HANDLERS.get(kind) if isinstance(kind, str) else None
            if handler is not None:
                handler(self, message)
        except Exception as exc:
            try:
                self._append_activity_log(f"UI queue erro: {exc}")
            except Exception:
                pass
