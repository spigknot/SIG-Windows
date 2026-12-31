"""Despacho síncrono da fila da interface. O orçamento e o agendamento ficam com o chamador."""
import tkinter as tk

import ui_messages_activity as activity
import ui_messages_tools as tools
import ui_messages_live as live
import ui_messages_assistant as assistant
import ui_messages_documents as documents
import ui_messages_updates as updates


HANDLERS = {
    "job": activity.job,
    "tree_size": activity.tree_size,
    "status": activity.status,
    "status_silent": activity.status_silent,
    "activity": activity.activity,
    "params_block": activity.params_block,
    "ffmpeg_command": activity.ffmpeg_command,
    "activity_line": activity.activity_line,
    "batch_error": activity.batch_error,
    "prep_count": activity.prep_count,
    "partial_report_offer": activity.partial_report_offer,
    "activity_step_finish": activity.activity_step_finish,
    "progress": activity.progress,
    "html_ready": activity.html_ready,
    "history_saved": activity.history_saved,
    "show_folder": activity.show_folder,
    "done": activity.done,
    "settings_key": tools.settings_key,
    "local_text_model_changed": tools.local_text_model_changed,
    "local_granite_model_changed": tools.local_granite_model_changed,
    "imei_result": tools.imei_result,
    "imei_error": tools.imei_error,
    "qrcode_shortened": tools.qrcode_shortened,
    "qrcode_shorten_error": tools.qrcode_shorten_error,
    "normal_record_done": live.normal_record_done,
    "live_display": live.live_display,
    "live_timestamp_data": live.live_timestamp_data,
    "live_payload": live.live_payload,
    "live_refinement_done": live.live_refinement_done,
    "live_display_2": live.live_display_2,
    "live_state": live.live_state,
    "live_error": live.live_error,
    "assistant_text_partial": assistant.assistant_text_partial,
    "assistant_text_result": assistant.assistant_text_result,
    "qualification_result": assistant.qualification_result,
    "qualification_error": assistant.qualification_error,
    "live_qualification_result": assistant.live_qualification_result,
    "live_qualification_error": assistant.live_qualification_error,
    "assistant_multi_text_result": assistant.assistant_multi_text_result,
    "assistant_multi_error": assistant.assistant_multi_error,
    "assistant_names_result": assistant.assistant_names_result,
    "assistant_task_error": assistant.assistant_task_error,
    "assistant_finished": assistant.assistant_finished,
    "document_clipboard_ready": documents.document_clipboard_ready,
    "document_clipboard_error": documents.document_clipboard_error,
    "document_preview_render_ready": documents.document_preview_render_ready,
    "document_preview_render_error": documents.document_preview_render_error,
    "document_save_ready": documents.document_save_ready,
    "document_save_error": documents.document_save_error,
    "document_viewer_ready": documents.document_viewer_ready,
    "document_viewer_error": documents.document_viewer_error,
    "update_available_sync": updates.update_available_sync,
    "update_sync_file_progress": updates.update_sync_file_progress,
    "update_sync_file_done": updates.update_sync_file_done,
    "update_not_found": updates.update_not_found,
    "update_check_error": updates.update_check_error,
    "update_progress": updates.update_progress,
    "update_error": updates.update_error,
    "update_ready": updates.update_ready,
    "update_ready_sync": updates.update_ready_sync,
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
