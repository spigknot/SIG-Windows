"""Validação, salvamento e cancelamento da janela de Configurações."""
from providers import (
    DEEPSEEK_API_NAMES,
    DEEPSEEK_TEXT_NAME,
    DEFAULT_SETTINGS,
    GROK_TEXT_API_NAMES,
    IA_PROXY_NAME,
    LOCAL_ASR_OFFLINE_NAMES,
    PARTS_EXTRACTION_LABELS,
    fallback_text_model_for_missing_api_key,
    fallback_transcription_server_for_missing_api_key,
    plausible_deepseek_api_key,
    plausible_xai_api_key,
)
from settings_store import save_settings
from tkinter import LEFT, messagebox, ttk


def build_footer(self, ui):
    buttons = ttk.Frame(ui.frame)
    buttons.grid(row=2, column=0, columnspan=2, sticky="e", pady=(6, 0))

    def save_and_close():
        painel = self.diarias_profiles_panel
        if painel is not None and painel.editing:
            ui.select_tab("Policial")
            ui.select_police("Diárias")
            painel.save_profile()
            return
        # Sem poda de local ausente: nome preservado (normalize) e bloqueio
        # sem rede na operação; combo em branco salva pelo holder.
        self._refresh_files_grok_limit_warning()
        selected_transcription = (
            ui.transcription_labels.get(ui.transcription_server_var.get(), "")
            or ui.rest_fallback["name"]
        )
        selected_streaming = (
            ui.streaming_transcription_labels.get(
                ui.streaming_transcription_server_var.get(), "")
            or ui.streaming_fallback["name"]
        )
        selected_history = ui.history_ui["labels"].get(ui.history_model_var.get(), "")
        selected_statement = ui.statement_ui["labels"].get(ui.statement_model_var.get(), "")
        api_key = ui.grok_api_key_var.get().strip()
        deepseek_api_key = ui.deepseek_api_key_var.get().strip()
        deepgram_api_key = ui.deepgram_api_key_var.get().strip()
        assemblyai_api_key = ui.assemblyai_api_key_var.get().strip()
        elevenlabs_api_key = ui.elevenlabs_api_key_var.get().strip()
        metamuse_api_key = ui.metamuse_api_key_var.get().strip()
        alibaba_api_key = ui.alibaba_api_key_var.get().strip()
        selected_transcription = fallback_transcription_server_for_missing_api_key(
            selected_transcription,
            api_key,
            deepgram_api_key,
            assemblyai_api_key,
            elevenlabs_api_key,
            metamuse_api_key,
            alibaba_api_key,
            ui.g_ai_studio_api_key_var.get().strip(),
        )
        selected_streaming = fallback_transcription_server_for_missing_api_key(
            selected_streaming,
            api_key,
            deepgram_api_key,
            assemblyai_api_key,
            elevenlabs_api_key,
            metamuse_api_key,
            alibaba_api_key,
            ui.g_ai_studio_api_key_var.get().strip(),
        )
        if selected_streaming in LOCAL_ASR_OFFLINE_NAMES:
            selected_streaming = DEFAULT_SETTINGS["transcription_streaming_server"]
        selected_history = fallback_text_model_for_missing_api_key(
            selected_history,
            api_key,
            deepseek_api_key,
        )
        selected_statement = fallback_text_model_for_missing_api_key(
            selected_statement,
            api_key,
            deepseek_api_key,
        )
        imei_api_key = ui.imei_api_key_var.get().strip()
        police_name = ui.police_name_var.get().strip()
        police_role = ui.police_role_var.get().strip()
        police_station = (
            ""
            if getattr(ui.police_station_entry, "_placeholder_active", False)
            else ui.police_station_var.get().strip()
        )
        police_delegate = ui.police_delegate_var.get().strip()
        police_city = (
            ""
            if getattr(ui.police_city_entry, "_placeholder_active", False)
            else ui.police_city_var.get().strip()
        )
        if api_key and not plausible_xai_api_key(api_key):
            messagebox.showerror(
                "sig",
                "A chave API da xAI deve começar com xai- e possuir exatamente 84 caracteres.",
                parent=ui.win,
            )
            return
        if deepseek_api_key and not plausible_deepseek_api_key(deepseek_api_key):
            messagebox.showerror(
                "sig",
                "A chave API do Deepseek deve começar com sk- e possuir exatamente 35 caracteres.",
                parent=ui.win,
            )
            return
        selected_models = (
            selected_transcription,
            selected_history,
            selected_statement,
        )
        if any(model in GROK_TEXT_API_NAMES for model in selected_models) and not api_key:
            messagebox.showerror("sig", "Insira uma chave API válida da xAI para selecionar este modelo.", parent=ui.win)
            return
        if any(model in DEEPSEEK_API_NAMES for model in selected_models) and not deepseek_api_key:
            messagebox.showerror(
                "sig",
                "Insira uma chave API válida do Deepseek para selecionar este modelo.",
                parent=ui.win,
            )
            return
        try:
            grok_chunk_ms = int(ui.grok_chunk_ms_var.get().strip())
        except ValueError:
            messagebox.showerror("sig", "Chunk size deve ser um número inteiro em milissegundos.", parent=ui.win)
            return
        if not 20 <= grok_chunk_ms <= 2000:
            messagebox.showerror("sig", "Chunk size deve ficar entre 20 e 2000 ms.", parent=ui.win)
            return
        extraction_key = next(
            (
                key
                for key, label in PARTS_EXTRACTION_LABELS.items()
                if label == ui.extraction_var.get()
            ),
            DEFAULT_SETTINGS["parts_extraction"],
        )
        selected_parts_model_name = ui.parts_model_labels.get(
            ui.parts_model_var.get(), IA_PROXY_NAME
        )
        selected_parts_model_name = fallback_text_model_for_missing_api_key(
            selected_parts_model_name,
            api_key,
            deepseek_api_key,
        )
        selected_parts_proxy_model = ui.parts_proxy_model_var.get()
        if (
            extraction_key == "ai"
            and selected_parts_model_name in GROK_TEXT_API_NAMES
            and not plausible_xai_api_key(api_key)
        ):
            messagebox.showerror(
                "sig", "Insira uma chave API válida da xAI para usar Grok na extração de partes.", parent=ui.win
            )
            return
        if (
            extraction_key == "ai"
            and selected_parts_model_name in DEEPSEEK_API_NAMES
            and not plausible_deepseek_api_key(deepseek_api_key)
        ):
            messagebox.showerror(
                "sig", "Insira uma chave API válida do Deepseek para usar DeepSeek na extração de partes.", parent=ui.win
            )
            return
        selected_qualification_model = ui.qualification_model_labels.get(
            ui.qualification_model_var.get(), IA_PROXY_NAME
        )
        selected_qualification_model = fallback_text_model_for_missing_api_key(
            selected_qualification_model,
            api_key,
            deepseek_api_key,
        )
        if (
            selected_qualification_model in GROK_TEXT_API_NAMES
            and not plausible_xai_api_key(api_key)
        ):
            messagebox.showerror(
                "sig", "Insira uma chave API válida da xAI para usar Grok na qualificação.", parent=ui.win
            )
            return
        if (
            selected_qualification_model in DEEPSEEK_API_NAMES
            and not plausible_deepseek_api_key(deepseek_api_key)
        ):
            messagebox.showerror(
                "sig", "Insira uma chave API válida do Deepseek para usar DeepSeek na qualificação.", parent=ui.win
            )
            return
        self.settings = save_settings(
            {
                "convert_parallel": ui.conv_var.get(),
                "transcribe_parallel": ui.req_var.get(),
                "vad_parallel": ui.vad_var.get(),
                "grok_chunk_ms": grok_chunk_ms,
                "grok_rest_requests": bool(ui.grok_rest_var.get()),
                "transcription_server": selected_transcription,
                "transcription_streaming_server": selected_streaming,
                "local_asr_offline_threads": self.settings.get("local_asr_offline_threads"),
                "local_asr_streaming_threads": self.settings.get("local_asr_streaming_threads"),
                "local_asr_model_threads": self.settings.get("local_asr_model_threads", {}),
                "history_model": selected_history,
                "history_reasoning": ui.history_reasoning_var.get(),
                "history_proxy_model": ui.history_proxy_model_var.get(),
                "statement_model": selected_statement,
                "statement_reasoning": ui.statement_reasoning_var.get(),
                "statement_proxy_model": ui.statement_proxy_model_var.get(),
                "parts_extraction": extraction_key,
                "parts_model": selected_parts_model_name,
                "parts_proxy_model": selected_parts_proxy_model,
                "parts_proxy_provider": (
                    "deepseek"
                    if selected_parts_proxy_model == DEEPSEEK_TEXT_NAME
                    else "grok"
                ),
                "parts_reasoning": ui.parts_reasoning_var.get(),
                "qualification_model": selected_qualification_model,
                "qualification_reasoning": ui.qualification_reasoning_var.get(),
                "qualification_proxy_model": ui.qualification_proxy_model_var.get(),
                "grok_api_key": api_key,
                "deepseek_api_key": deepseek_api_key,
                "deepgram_api_key": deepgram_api_key,
                "assemblyai_api_key": assemblyai_api_key,
                "elevenlabs_api_key": elevenlabs_api_key,
                "metamuse_api_key": metamuse_api_key,
                "alibaba_api_key": alibaba_api_key,
                "gcloud_api_key": self.settings.get("gcloud_api_key", ""),
                "g_ai_studio_api_key": ui.g_ai_studio_api_key_var.get().strip(),
                "stt_keyword_profiles": {
                    nome: list(termos) for nome, termos in ui.keywords_profiles_edit.items()
                },
                # Perfil ativo (escolhido no seletor das telas): entra no
                # save porque o normalize parte dos defaults — sem esta
                # linha, salvar as Configurações desligaria as keywords.
                "stt_keyword_profile": str(self.settings.get("stt_keyword_profile") or ""),
                "multi_transcription_models": list(
                    self.settings.get("multi_transcription_models") or []
                ),
                "imei_api_key": imei_api_key,
                "police_name": police_name,
                "police_role": police_role,
                "police_station": police_station,
                "police_delegate": police_delegate,
                "police_city": police_city,
            }
        )
        self._refresh_server_label()
        self._refresh_live_grok_controls()
        self._refresh_files_grok_limit_warning()
        ui.win.destroy()

    def cancel_or_back():
        painel = ui.win.diarias_profiles_panel
        if painel is not None and painel.editing:
            ui.select_tab("Policial")
            ui.select_police("Diárias")
            if ui.win.diarias_profiles_panel.has_unsaved_changes() and not messagebox.askyesno(
                "Alterações não salvas",
                "Ao voltar, as alterações não salvas do perfil serão perdidas. Deseja continuar?",
                parent=ui.win,
            ):
                return
            ui.win.diarias_profiles_panel.cancel_edit()
            return
        ui.win.destroy()

    ui.cancel_button = ttk.Button(buttons, text="Cancelar", command=cancel_or_back)
    ui.cancel_button.pack(side=LEFT, padx=(0, 8))
    ttk.Button(buttons, text="Salvar", command=save_and_close).pack(side=LEFT)
