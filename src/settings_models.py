"""Seletores de transcrição e texto, modelos locais e controles dependentes de chaves."""
import tkinter as tk
from local_asr_panel import open_local_asr_dialog
from providers import (
    ALIBABA_API_NAME,
    ASSEMBLYAI_API_NAME,
    DEEPGRAM_API_NAME,
    DEEPSEEK_API_NAMES,
    DEEPSEEK_TEXT_NAME,
    DEFAULT_SETTINGS,
    ELEVENLABS_API_NAME,
    GEMINI_API_NAME,
    GROK_API_NAME,
    GROK_NON_REASONING_TEXT_NAME,
    GROK_TEXT_API_NAMES,
    GROK_TEXT_NAME,
    IA_PROXY_NAME,
    LOCAL_TEXT_SERVER_NAME,
    META_MUSE_API_NAME,
    PARTS_EXTRACTION_LABELS,
    fallback_text_model_for_missing_api_key,
    local_asr_model_id_for_server,
    plausible_assemblyai_api_key,
    plausible_deepseek_api_key,
    plausible_elevenlabs_api_key,
    plausible_xai_api_key,
    read_rest_transcription_servers,
    read_streaming_transcription_servers,
    read_text_models,
    text_model_label,
    transcription_server_label,
)
from settings_store import local_asr_threads_for, save_settings
from tkinter import LEFT, StringVar, messagebox, ttk
from ui_widgets import create_info_marker


def build_models(self, ui):
    # Dois seletores independentes: REST/offline (microfone branco e lote) e
    # Streaming/WebSocket (microfone vermelho e controles ao vivo).
    transcription_server_row = 0
    ttk.Label(ui.transcription_frame, text="REST / offline").grid(
        row=transcription_server_row, column=0, sticky="w", pady=5, padx=(0, 12)
    )
    rest_transcription_combo = ttk.Combobox(
        ui.transcription_frame,
        textvariable=ui.transcription_server_var,
        state="readonly",
        width=44,
    )
    rest_transcription_combo.grid(
        row=transcription_server_row, column=1, sticky="ew", pady=5
    )

    ui.streaming_transcription_server_var = StringVar(master=self.root)
    ui.streaming_transcription_labels: dict[str, str] = {}
    refreshing_streaming_servers = False
    # REST e streaming: nome local configurado ausente do
    # catálogo (desinstalado) fica em branco no combo, mas SALVAR preserva
    # o nome — nunca cai no primeiro item (remoto) sem escolha do usuário.
    ui.rest_fallback = {
        "name": str(self.settings.get("transcription_server") or "").strip()
    }
    ui.streaming_fallback = {
        "name": (
            str(self.settings.get("transcription_streaming_server") or "").strip()
            or str(self.settings.get("transcription_server") or "").strip()
        )
    }
    def filtrar_servidores_plausiveis(servidores):
        return [
            server
            for server in servidores
            if (server["name"] != GROK_API_NAME or plausible_xai_api_key(ui.grok_api_key_var.get()))
            and (
                server["name"] != DEEPGRAM_API_NAME
                or bool(ui.deepgram_api_key_var.get().strip())
            )
            and (
                server["name"] != ASSEMBLYAI_API_NAME
                or plausible_assemblyai_api_key(ui.assemblyai_api_key_var.get())
            )
            and (
                server["name"] != ELEVENLABS_API_NAME
                or plausible_elevenlabs_api_key(ui.elevenlabs_api_key_var.get())
            )
            and (
                server["name"] != META_MUSE_API_NAME
                or bool(ui.metamuse_api_key_var.get().strip())
            )
            and (
                server["name"] != ALIBABA_API_NAME
                or bool(ui.alibaba_api_key_var.get().strip())
            )
            and (
                server["name"] != GEMINI_API_NAME
                or bool(ui.g_ai_studio_api_key_var.get().strip())
            )
        ]

    def refresh_transcription_servers(preferred_name: str | None = None):
        if ui.refreshing_transcription_servers:
            return
        ui.refreshing_transcription_servers = True
        try:
            servidores = filtrar_servidores_plausiveis(
                read_rest_transcription_servers()
            )
            ui.transcription_labels = {
                transcription_server_label(server): server["name"]
                for server in servidores
            }
            rest_transcription_combo.configure(values=list(ui.transcription_labels))
            previous_rest = (
                ui.transcription_labels.get(ui.transcription_server_var.get())
                or ui.rest_fallback["name"]
            )
            target_name = preferred_name or previous_rest or self.settings.get("transcription_server")
            if target_name:
                ui.rest_fallback["name"] = target_name
            selected_label = next(
                (label for label, name in ui.transcription_labels.items()
                 if name == target_name),
                "",
            )
            ui.transcription_server_var.set(selected_label)
        finally:
            ui.refreshing_transcription_servers = False

    def refresh_streaming_transcription_servers(preferred_name: str | None = None):
        nonlocal refreshing_streaming_servers
        if refreshing_streaming_servers:
            return
        refreshing_streaming_servers = True
        try:
            servidores = filtrar_servidores_plausiveis(
                read_streaming_transcription_servers()
            )
            ui.streaming_transcription_labels = {
                transcription_server_label(server): server["name"]
                for server in servidores
            }
            streaming_transcription_combo.configure(
                values=list(ui.streaming_transcription_labels)
            )
            previous_streaming = (
                ui.streaming_transcription_labels.get(
                    ui.streaming_transcription_server_var.get())
                or ui.streaming_fallback["name"]
            )
            target_name = (
                preferred_name
                or previous_streaming
                or self.settings.get("transcription_streaming_server")
                or self.settings.get("transcription_server")
            )
            if target_name:
                ui.streaming_fallback["name"] = target_name
            selected_label = next(
                (label for label, name in ui.streaming_transcription_labels.items()
                 if name == target_name),
                "",
            )
            ui.streaming_transcription_server_var.set(selected_label)
        finally:
            refreshing_streaming_servers = False

    def abrir_modelos_locais(category: str):
        def models_changed():
            # Local desinstalado NÃO é podado da seleção: o nome fica
            # preservado (normalize) e a operação bloqueia sem rede na UI.
            self._refresh_files_grok_limit_warning()
            refresh_transcription_servers(
                ui.transcription_labels.get(ui.transcription_server_var.get())
            )
            refresh_streaming_transcription_servers(
                ui.streaming_transcription_labels.get(
                    ui.streaming_transcription_server_var.get()
                )
            )

        def save_model_threads(model_id, threads):
            per_model = dict(self.settings.get("local_asr_model_threads", {}))
            if per_model.get(model_id) != threads:
                per_model[model_id] = threads
                self.settings = save_settings({
                    **self.settings, "local_asr_model_threads": per_model,
                })

        def apply_recommendation(server_name, threads):
            model_id = local_asr_model_id_for_server(server_name)
            if model_id:
                save_model_threads(model_id, threads)

        def apply_recommendations(aplicacoes):
            # Thread ideal de CADA modelo instalado medido, gravada de
            # uma vez (sem selecionar modelo nenhum).
            per_model = dict(self.settings.get("local_asr_model_threads", {}))
            changed = False
            for server_name, threads in aplicacoes:
                model_id = local_asr_model_id_for_server(server_name)
                if model_id and per_model.get(model_id) != threads:
                    per_model[model_id] = threads
                    changed = True
            if changed:
                self.settings = save_settings({
                    **self.settings, "local_asr_model_threads": per_model,
                })

        dialogo_modelos = open_local_asr_dialog(
            ui.win,
            category=category,
            on_models_changed=models_changed,
            on_apply_recommendation=apply_recommendation,
            on_apply_recommendations=apply_recommendations,
            get_threads=lambda model_id: local_asr_threads_for(
                self.settings, model_id, category),
            on_threads_changed=save_model_threads,
        )

        def _atualizar_ao_fechar(event, _dialogo=dialogo_modelos):
            # Cobre instalação concluída sem o callback models_changed
            # (ex.: modal fechado antes do dreno da UI): ao fechar,
            # relê os instalados e atualiza os seletores.
            if event.widget is not _dialogo:
                return
            models_changed()

        try:
            dialogo_modelos.bind("<Destroy>", _atualizar_ao_fechar, add="+")
        except tk.TclError:
            pass

    ttk.Button(
        ui.transcription_frame,
        text="Adicionar / gerenciar modelo local...",
        command=lambda: abrir_modelos_locais("offline"),
    ).grid(row=1, column=1, sticky="w", pady=(0, 4))

    ttk.Label(ui.transcription_frame, text="Streaming / WebSocket").grid(
        row=3, column=0, sticky="w", pady=5, padx=(0, 12)
    )
    streaming_transcription_combo = ttk.Combobox(
        ui.transcription_frame,
        textvariable=ui.streaming_transcription_server_var,
        state="readonly",
        width=44,
        height=16,
    )
    streaming_transcription_combo.grid(row=3, column=1, sticky="ew", pady=5)
    ttk.Button(
        ui.transcription_frame,
        text="Adicionar / gerenciar modelo local...",
        command=lambda: abrir_modelos_locais("streaming"),
    ).grid(row=4, column=1, sticky="w", pady=(0, 4))

    def primary_server_changed(*_args):
        refresh_transcription_servers(
            ui.transcription_labels.get(ui.transcription_server_var.get())
        )
        refresh_chunk_visibility()

    def streaming_server_changed(*_args):
        refresh_chunk_visibility()

    chunk_size_row = 6
    chunk_controls = ttk.Frame(ui.transcription_frame, style="Settings.Inner.TFrame")
    chunk_label = ttk.Label(
        chunk_controls,
        text="Chunk size:",
        width=12,
        anchor="w",
        style="Settings.TLabel",
    )
    chunk_label.pack(side=tk.LEFT, padx=(0, 10))
    grok_chunk_entry = ttk.Combobox(
        chunk_controls,
        textvariable=ui.grok_chunk_ms_var,
        values=("50", "100", "200", "500", "1000"),
        state="readonly",
        width=8,
    )
    grok_chunk_entry.pack(side=tk.LEFT)

    chunk_help = create_info_marker(
        chunk_controls, "Chunk size do Grok",
        "Define, em milissegundos, o tamanho de cada pedaço de áudio enviado ao streaming do Grok.\n\n"
        "O valor recomendado pela xAI é 100 ms. Não altere esta configuração se não souber exatamente "
        "o que está fazendo.",
    )
    chunk_help.pack(side=tk.LEFT, padx=(5, 0))
    chunk_controls.grid(row=chunk_size_row, column=1, columnspan=3, sticky="w", pady=5)

    rest_controls = ttk.Frame(ui.transcription_frame, style="Settings.Inner.TFrame")

    def confirm_grok_rest():
        if not ui.grok_rest_var.get():
            return
        confirmed = messagebox.askyesno(
            "Requisições REST do Grok",
            "Esta opção desativa o streaming WebSocket do Grok e envia o áudio em janelas REST, "
            "como no Granite NAR.\n\n"
            "Os rascunhos seguirão o intervalo t= selecionado, mas a atualização poderá ter mais atraso "
            "e o consumo de requisições será maior.\n\n"
            "Tem certeza que deseja usar Requisições REST?",
            parent=ui.win,
        )
        if not confirmed:
            ui.grok_rest_var.set(False)

    rest_check = ttk.Checkbutton(
        rest_controls,
        text="Requisições REST",
        variable=ui.grok_rest_var,
        command=confirm_grok_rest,
        style="Settings.TCheckbutton",
    )
    rest_check.pack(side=tk.LEFT)

    def refresh_chunk_visibility(*_args):
        selected_name = ui.streaming_transcription_labels.get(
            ui.streaming_transcription_server_var.get(), ""
        )
        if selected_name == GROK_API_NAME:
            chunk_controls.grid_configure(row=chunk_size_row, column=1)
            rest_controls.grid_configure(row=chunk_size_row + 1, column=1, sticky="w")
            chunk_controls.grid()
            rest_controls.grid()
        else:
            chunk_controls.grid_remove()
            rest_controls.grid_remove()
        if ui.janela_montada["pronta"]:
            ui.resize()

    def _postcommand_rest():
        # Ao abrir a lista, relê os instalados (N560 recém-instalado
        # aparece mesmo sem callback) preservando a seleção atual.
        refresh_transcription_servers(
            ui.transcription_labels.get(ui.transcription_server_var.get())
        )
        refresh_chunk_visibility()

    def _postcommand_streaming():
        refresh_streaming_transcription_servers(
            ui.streaming_transcription_labels.get(
                ui.streaming_transcription_server_var.get()
            )
        )
        refresh_chunk_visibility()

    rest_transcription_combo.configure(postcommand=_postcommand_rest)
    streaming_transcription_combo.configure(postcommand=_postcommand_streaming)

    refresh_transcription_servers()
    refresh_streaming_transcription_servers()
    ui.transcription_server_var.trace_add("write", primary_server_changed)
    ui.streaming_transcription_server_var.trace_add(
        "write", streaming_server_changed
    )
    refresh_chunk_visibility()
    proxy_model_options = (
        GROK_NON_REASONING_TEXT_NAME,
        GROK_TEXT_NAME,
        DEEPSEEK_TEXT_NAME,
    )

    def set_menu_value(variable: StringVar, display: StringVar, value: str):
        variable.set(value)
        display.set(value)

    def configure_menu(menu, variable: StringVar, display: StringVar, values: tuple[str, ...]):
        menu.delete(0, tk.END)
        selected_value = variable.get()
        if selected_value not in values:
            selected_value = values[0]
            variable.set(selected_value)
        display.set(selected_value)
        for value in values:
            menu.add_command(
                label=value,
                command=lambda selected=value, target=variable, label_var=display: set_menu_value(
                    target, label_var, selected
                ),
            )

    def refresh_model_reasoning_controls(
        selected_name: str,
        proxy_model_var: StringVar,
        proxy_model_frame,
        proxy_model_menu,
        proxy_model_display: StringVar,
        reasoning_var: StringVar,
        current_reasoning_frame,
        reasoning_menu,
        reasoning_display: StringVar,
        proxy_model_row: int,
        current_reasoning_row: int,
    ):
        is_proxy = selected_name == IA_PROXY_NAME
        if is_proxy:
            proxy_model_frame.grid(row=proxy_model_row, column=1, columnspan=3, sticky="w", pady=5)
            configure_menu(proxy_model_menu, proxy_model_var, proxy_model_display, proxy_model_options)
            actual_model = proxy_model_var.get()
            # IA-Proxy usa reasoning fixo: low para Grok e none para
            # DeepSeek. Os níveis avançados só ficam disponíveis nas
            # opções de acesso direto, com a respectiva API key.
            current_reasoning_frame.grid_remove()
            reasoning_var.set("none" if actual_model == DEEPSEEK_TEXT_NAME else "low")
            reasoning_display.set(reasoning_var.get())
            return
        else:
            proxy_model_frame.grid_remove()
            actual_model = selected_name
        if actual_model == DEEPSEEK_TEXT_NAME:
            reasoning_options = ("none", "low", "high", "max")
        elif actual_model == GROK_TEXT_NAME:
            reasoning_options = ("low", "medium", "high", "xhigh")
        else:
            current_reasoning_frame.grid_remove()
            return
        configure_menu(reasoning_menu, reasoning_var, reasoning_display, reasoning_options)
        current_reasoning_frame.grid(
            row=current_reasoning_row, column=1, columnspan=3, sticky="w", pady=5
        )

    def make_single_text_section(
        section_frame,
        *,
        model_var,
        reasoning_var,
        proxy_var,
        settings_model_key,
        settings_reasoning_key,
        settings_proxy_key,
        model_labels_holder,
        label_text,
    ):
        model_label = ttk.Label(section_frame, text=label_text)
        model_label.grid(row=0, column=0, sticky="w", pady=5, padx=(0, 12))
        model_combo = ttk.Combobox(
            section_frame, textvariable=model_var, state="readonly", width=44
        )
        model_combo.grid(row=0, column=1, sticky="ew", pady=5)

        proxy_model_frame = ttk.Frame(section_frame, style="Settings.Inner.TFrame")
        ttk.Label(
            proxy_model_frame,
            text="Modelo",
            width=12,
            anchor="w",
            style="Settings.TLabel",
        ).pack(side=LEFT, padx=(0, 10))
        proxy_display_var = StringVar(master=self.root, value=proxy_var.get())
        proxy_button = ttk.Menubutton(proxy_model_frame, textvariable=proxy_display_var, width=30)
        proxy_menu = tk.Menu(proxy_button, tearoff=False)
        proxy_button.configure(menu=proxy_menu)
        proxy_button.pack(side=LEFT)

        reasoning_frame = ttk.Frame(section_frame, style="Settings.Inner.TFrame")
        ttk.Label(
            reasoning_frame,
            text="Raciocínio:",
            width=12,
            anchor="w",
            style="Settings.TLabel",
        ).pack(side=LEFT, padx=(0, 10))
        reasoning_display_var = StringVar(master=self.root, value=reasoning_var.get())
        reasoning_button = ttk.Menubutton(
            reasoning_frame, textvariable=reasoning_display_var, width=12
        )
        reasoning_menu = tk.Menu(reasoning_button, tearoff=False)
        reasoning_button.configure(menu=reasoning_menu)
        reasoning_button.pack(side=LEFT)

        def refresh(preferred_name: str | None = None):
            current_name = model_labels_holder.get(model_var.get(), "")
            available_models = [
                model for model in read_text_models()
                if (
                    model["name"] not in GROK_TEXT_API_NAMES
                    or plausible_xai_api_key(ui.grok_api_key_var.get())
                ) and (
                    model["name"] not in DEEPSEEK_API_NAMES
                    or plausible_deepseek_api_key(ui.deepseek_api_key_var.get())
                )
            ]
            model_labels_holder.clear()
            # O rótulo vem do modelo anunciado pelo servidor local.
            model_labels_holder.update({
                text_model_label(model): model["name"]
                for model in available_models
            })
            model_combo.configure(values=list(model_labels_holder))
            target = (
                preferred_name
                or current_name
                or str(self.settings.get(settings_model_key) or "")
            )
            target = fallback_text_model_for_missing_api_key(
                target,
                ui.grok_api_key_var.get(),
                ui.deepseek_api_key_var.get(),
            )
            if target not in model_labels_holder.values():
                target = (
                    LOCAL_TEXT_SERVER_NAME
                    if LOCAL_TEXT_SERVER_NAME in model_labels_holder.values()
                    else IA_PROXY_NAME
                )
            label = next(
                (item for item, name in model_labels_holder.items() if name == target),
                next(iter(model_labels_holder), ""),
            )
            model_var.set(label)
            configure_menu(proxy_menu, proxy_var, proxy_display_var, proxy_model_options)
            refresh_reasoning_controls()

        def refresh_reasoning_controls(*_args):
            refresh_model_reasoning_controls(
                model_labels_holder.get(model_var.get(), ""),
                proxy_var,
                proxy_model_frame,
                proxy_menu,
                proxy_display_var,
                reasoning_var,
                reasoning_frame,
                reasoning_menu,
                reasoning_display_var,
                1,
                2,
            )

        refresh()
        model_var.trace_add("write", refresh_reasoning_controls)
        proxy_var.trace_add("write", refresh_reasoning_controls)
        return {
            "labels": model_labels_holder,
            "refresh": refresh,
            "label": model_label,
            "combo": model_combo,
            "hideable": [model_label, model_combo, proxy_model_frame, reasoning_frame],
        }

    ui.history_ui = make_single_text_section(
        ui.history_frame,
        model_var=ui.history_model_var,
        reasoning_var=ui.history_reasoning_var,
        proxy_var=ui.history_proxy_model_var,
        settings_model_key="history_model",
        settings_reasoning_key="history_reasoning",
        settings_proxy_key="history_proxy_model",
        model_labels_holder=ui.history_model_labels,
        label_text="Modelo de histórico",
    )
    ui.statement_ui = make_single_text_section(
        ui.statement_frame,
        model_var=ui.statement_model_var,
        reasoning_var=ui.statement_reasoning_var,
        proxy_var=ui.statement_proxy_model_var,
        settings_model_key="statement_model",
        settings_reasoning_key="statement_reasoning",
        settings_proxy_key="statement_proxy_model",
        model_labels_holder=ui.statement_model_labels,
        label_text="Modelo de oitiva",
    )

    def make_single_model_section(
        section_frame,
        *,
        model_var,
        reasoning_var,
        proxy_var,
        settings_model_key,
        settings_reasoning_key,
        settings_proxy_key,
        model_labels_holder,
        start_row: int = 0,
    ):
        model_row = start_row
        model_label = ttk.Label(section_frame, text="Modelo:")
        model_label.grid(row=model_row, column=0, sticky="w", pady=5, padx=(0, 12))
        model_combo = ttk.Combobox(
            section_frame,
            textvariable=model_var,
            state="readonly",
            width=44,
        )
        model_combo.grid(row=model_row, column=1, sticky="ew", pady=5)

        proxy_model_row = model_row + 1
        proxy_model_frame = ttk.Frame(section_frame, style="Settings.Inner.TFrame")
        ttk.Label(
            proxy_model_frame,
            text="Modelo",
            width=12,
            anchor="w",
            style="Settings.TLabel",
        ).pack(
            side=LEFT, padx=(0, 10)
        )
        proxy_model_display_var = StringVar(master=self.root, value=proxy_var.get())
        proxy_model_button = ttk.Menubutton(
            proxy_model_frame, textvariable=proxy_model_display_var, width=30
        )
        proxy_model_menu = tk.Menu(proxy_model_button, tearoff=False)
        proxy_model_button.configure(menu=proxy_model_menu)
        proxy_model_button.pack(side=LEFT)

        reasoning_row = model_row + 2
        reasoning_frame = ttk.Frame(section_frame, style="Settings.Inner.TFrame")
        ttk.Label(
            reasoning_frame,
            text="Raciocínio:",
            width=12,
            anchor="w",
            style="Settings.TLabel",
        ).pack(side=LEFT, padx=(0, 10))
        reasoning_display_var = StringVar(master=self.root, value=reasoning_var.get())
        reasoning_button = ttk.Menubutton(
            reasoning_frame, textvariable=reasoning_display_var, width=12
        )
        reasoning_menu = tk.Menu(reasoning_button, tearoff=False)
        reasoning_button.configure(menu=reasoning_menu)
        reasoning_button.pack(side=LEFT)

        def refresh():
            current_name = model_labels_holder.get(model_var.get(), "")
            model_labels_holder.clear()
            model_labels_holder.update(ui.history_ui["labels"])
            model_combo.configure(values=list(model_labels_holder))
            current = (
                current_name
                or str(self.settings.get(settings_model_key) or IA_PROXY_NAME)
            )
            target = fallback_text_model_for_missing_api_key(
                current,
                ui.grok_api_key_var.get(),
                ui.deepseek_api_key_var.get(),
            )
            if target not in model_labels_holder.values():
                target = (
                    LOCAL_TEXT_SERVER_NAME
                    if LOCAL_TEXT_SERVER_NAME in model_labels_holder.values()
                    else IA_PROXY_NAME
                )
            target_label = next(
                (label for label, name in model_labels_holder.items() if name == target),
                next(iter(model_labels_holder), ""),
            )
            if model_var.get() != target_label:
                model_var.set(target_label)
            configure_menu(
                proxy_model_menu,
                proxy_var,
                proxy_model_display_var,
                proxy_model_options,
            )
            refresh_reasoning_controls()

        def refresh_reasoning_controls(*_args):
            refresh_model_reasoning_controls(
                model_labels_holder.get(model_var.get(), ""),
                proxy_var,
                proxy_model_frame,
                proxy_model_menu,
                proxy_model_display_var,
                reasoning_var,
                reasoning_frame,
                reasoning_menu,
                reasoning_display_var,
                proxy_model_row,
                reasoning_row,
            )

        refresh()
        model_var.trace_add("write", refresh_reasoning_controls)
        proxy_var.trace_add("write", refresh_reasoning_controls)
        refresh_reasoning_controls()
        return {
            "labels": model_labels_holder,
            "refresh": refresh,
            "label": model_label,
            "combo": model_combo,
            "hideable": [model_label, model_combo, proxy_model_frame, reasoning_frame],
        }

    extraction_row = 0
    ttk.Label(ui.extraction_frame, text="Método").grid(
        row=extraction_row,
        column=0,
        sticky="w",
        pady=5,
        padx=(0, 12),
    )
    extraction_combo = ttk.Combobox(
        ui.extraction_frame,
        textvariable=ui.extraction_var,
        values=list(PARTS_EXTRACTION_LABELS.values()),
        state="readonly",
        width=25,
    )
    extraction_combo.grid(row=extraction_row, column=1, sticky="ew", pady=5)

    extraction_ui = make_single_model_section(
        ui.extraction_frame,
        model_var=ui.parts_model_var,
        reasoning_var=ui.parts_reasoning_var,
        proxy_var=ui.parts_proxy_model_var,
        settings_model_key="parts_model",
        settings_reasoning_key="parts_reasoning",
        settings_proxy_key="parts_proxy_model",
        model_labels_holder=ui.parts_model_labels,
        start_row=1,
    )

    def refresh_extraction_visibility(*_args):
        extraction_key = next(
            (
                key
                for key, label in PARTS_EXTRACTION_LABELS.items()
                if label == ui.extraction_var.get()
            ),
            DEFAULT_SETTINGS["parts_extraction"],
        )
        if extraction_key == "ai":
            extraction_ui["refresh"]()
            # Apenas o rótulo e o seletor do modelo são mostrados aqui; o
            # refresh_reasoning_controls decide sozinho a visibilidade do
            # seletor de modelo do IA-Proxy e do raciocínio.
            extraction_ui["label"].grid()
            extraction_ui["combo"].grid()
        else:
            for widget in extraction_ui["hideable"]:
                widget.grid_remove()

    ui.extraction_var.trace_add("write", refresh_extraction_visibility)
    ui.parts_model_var.trace_add("write", refresh_extraction_visibility)
    refresh_extraction_visibility()

    qualification_ui = make_single_model_section(
        ui.qualification_frame,
        model_var=ui.qualification_model_var,
        reasoning_var=ui.qualification_reasoning_var,
        proxy_var=ui.qualification_proxy_model_var,
        settings_model_key="qualification_model",
        settings_reasoning_key="qualification_reasoning",
        settings_proxy_key="qualification_proxy_model",
        model_labels_holder=ui.qualification_model_labels,
    )

    def refresh_api_key_dependent_selectors(*_args):
        refresh_transcription_servers(
            ui.transcription_labels.get(ui.transcription_server_var.get())
        )
        refresh_streaming_transcription_servers(
            ui.streaming_transcription_labels.get(
                ui.streaming_transcription_server_var.get()
            )
        )
        refresh_chunk_visibility()
        ui.history_ui["refresh"]()
        ui.statement_ui["refresh"]()
        refresh_extraction_visibility()
        qualification_ui["refresh"]()

    def refresh_discovered_model_labels():
        if ui.win.winfo_exists():
            refresh_transcription_servers(
                ui.transcription_labels.get(ui.transcription_server_var.get())
            )
            refresh_streaming_transcription_servers(
                ui.streaming_transcription_labels.get(
                    ui.streaming_transcription_server_var.get()
                )
            )
            refresh_chunk_visibility()
            ui.history_ui["refresh"]()
            ui.statement_ui["refresh"]()
            extraction_ui["refresh"]()
            qualification_ui["refresh"]()

    self._refresh_local_text_model_labels = refresh_discovered_model_labels
    self._refresh_local_granite_model_labels = refresh_discovered_model_labels

    for api_key_variable in (
        ui.grok_api_key_var,
        ui.deepseek_api_key_var,
        ui.deepgram_api_key_var,
        ui.assemblyai_api_key_var,
        ui.elevenlabs_api_key_var,
        ui.metamuse_api_key_var,
        ui.alibaba_api_key_var,
        ui.g_ai_studio_api_key_var,
    ):
        api_key_variable.trace_add("write", refresh_api_key_dependent_selectors)
