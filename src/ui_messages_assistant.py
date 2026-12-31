"""Assistente de texto e qualificação. Mensagens tratadas na thread Tk."""
from qualification import LIVE_QUALIFICATION_FIELD_IDS, format_occurrence_qualification, parse_qualification_json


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
