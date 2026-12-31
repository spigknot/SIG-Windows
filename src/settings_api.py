"""Campos de chaves de API, importação e visibilidade."""
from pathlib import Path
from providers import parse_api_keys_text
from tkinter import RIGHT, StringVar, X, filedialog, messagebox, ttk
from ui_widgets import create_tooltip


API_KEY_VISIBILITY_ICON_SIZE = 22
# Tamanho mínimo do desenho ao encolher o ícone para casar a altura do botão.
API_KEY_VISIBILITY_ICON_MIN_SIZE = 14
# Respiro entre o botão do olho e o botão IMPORTAR (não podem ficar encostados).
API_KEY_EYE_GAP = 10
# Cinza dos outros ícones desenhados pelo app (paste/copiar/gear).
API_KEY_VISIBILITY_ICON_COLOR = "#263735"
# Largura da coluna de rótulos da aba Chaves API. Os 190px originais existiam
# por causa do rótulo longo "Chave API do IMEI Check" (hoje "IMEI Check");
# com 98px — que ainda cabe no rótulo mais largo, "AssemblyAI" — os campos
# começam 92px mais à esquerda.
API_KEY_LABEL_COLUMN_WIDTH = 98
# Valor ANTIGO da mesma coluna: é a base do ganho de 25% medido pelos testes.
API_KEY_LABEL_COLUMN_LEGACY_WIDTH = 190
# Largura dos campos de chave EM CARACTERES (era 60). 76 = 60 * 1,25 arredondado
# PARA CIMA, porque a quantização em caracteres não dá 25% exatos: o Tk pede
# (caracteres * largura do caractere + padding), então 75 caracteres dariam
# 456px (24,6%). Em caracteres os 25% acompanham a fonte, portanto valem em
# qualquer DPI. Também é o que mantém a janela no tamanho atual: o Tk dimensiona
# a janela de Configurações pela requisição da aba ATIVA, e só estreitar a coluna
# de rótulos faria a janela encolher junto (medido: 366 → 428px, em vez de 462px).
API_KEY_ENTRY_WIDTH_CHARS = 76
# Valor ANTIGO da mesma largura em caracteres: base medida pelo teste da UI.
API_KEY_ENTRY_WIDTH_LEGACY_CHARS = 60
# Ganho mínimo exigido nos campos de chave (vacina da UI em scripts/ui_smoke.py).
API_KEY_FIELD_MIN_GROWTH = 1.25
# Padding horizontal do LabelFrame (12+12) + borda (2+2) de cada seção de
# chaves: é o que sobra entre a largura da seção e a coluna do rótulo + campo.
API_KEY_SECTION_HORIZONTAL_MARGIN = 28


def build_api(self, ui):
    def make_api_section(parent, title: str):
        section = ttk.LabelFrame(
            parent,
            text=title,
            padding=(12, 8),
            style="Settings.TLabelframe",
        )
        section.pack(fill=X, anchor="n", pady=(0, 8))
        # Coluna do rótulo estreita (era 190px): é o que faz os campos
        # começarem mais à esquerda. O Tk nunca renderiza a coluna menor que
        # o rótulo mais largo dela, então nenhum rótulo é cortado.
        section.columnconfigure(0, minsize=API_KEY_LABEL_COLUMN_WIDTH)
        section.columnconfigure(1, weight=1)
        return section

    api_import_frame = ttk.Frame(ui.api_tab, style="Settings.Inner.TFrame")
    api_import_frame.pack(anchor="e", pady=(0, 8))
    # Uma única seção para TODAS as chaves de modelo: transcrição e texto
    # juntas, na ordem pedida pelo usuário (Deepseek, xAI, Meta, ElevenLabs,
    # Deepgram, AssemblyAI, Alibaba). Labels exatas, sem alterações.
    ui.api_models_frame = make_api_section(ui.api_tab, "Modelos")
    ui.api_imei_frame = make_api_section(ui.api_tab, "IMEI CHECK")

    # Campos de chave da aba inteira (Modelos + IMEI CHECK): o botão de olho
    # mostra/esconde todos de uma vez.
    api_key_entries: list[ttk.Entry] = []

    def add_api_field(section, row: int, label: str, variable: StringVar, help_text: str = ""):
        ttk.Label(section, text=label).grid(
            row=row, column=0, sticky="w", pady=5, padx=(0, 12)
        )
        entry = ttk.Entry(
            section,
            textvariable=variable,
            show="*",
            width=API_KEY_ENTRY_WIDTH_CHARS,
        )
        entry.grid(row=row, column=1, sticky="ew", pady=5)
        if help_text:
            create_tooltip(entry, help_text)
        api_key_entries.append(entry)
        return entry

    add_api_field(
        ui.api_models_frame,
        0,
        "Deepseek",
        ui.deepseek_api_key_var,
        "Obrigatória para selecionar modelos DeepSeek V4.",
    )
    add_api_field(
        ui.api_models_frame,
        1,
        "xAI",
        ui.grok_api_key_var,
        "Obrigatória para selecionar modelos da xAI em transcrição ou texto.",
    )
    add_api_field(
        ui.api_models_frame,
        2,
        "Meta",
        ui.metamuse_api_key_var,
        "Preencha para liberar o Meta Muse Voice na lista de transcrição.",
    )
    add_api_field(
        ui.api_models_frame,
        3,
        "ElevenLabs",
        ui.elevenlabs_api_key_var,
        "Preencha para liberar o Scribe v2 Realtime da ElevenLabs na lista de transcrição.",
    )
    add_api_field(
        ui.api_models_frame,
        4,
        "Deepgram",
        ui.deepgram_api_key_var,
        "Preencha para liberar o modelo Nova 3 do Deepgram na lista de transcrição.",
    )
    add_api_field(
        ui.api_models_frame,
        5,
        "AssemblyAI",
        ui.assemblyai_api_key_var,
        "Preencha para liberar o modelo AssemblyAI Universal-3.5 Pro na lista de transcrição.",
    )
    add_api_field(
        ui.api_models_frame,
        6,
        "Alibaba",
        ui.alibaba_api_key_var,
        "Preencha para liberar o Alibaba Fun ASR/Qwen na lista de transcrição.",
    )
    add_api_field(ui.api_imei_frame, 0, "IMEI Check", ui.imei_api_key_var)
    add_api_field(ui.api_models_frame, 7, "G AI Studio", ui.g_ai_studio_api_key_var,
                  "Preencha para liberar Gemini 3.5 Transcribe (REST e WebSocket).")

    # Botão de olho da aba (fica no topo, ao lado do IMPORTAR): revela as
    # chaves dos campos e, já reveladas, vira o olho cortado com a função de
    # esconder. A criação do botão em si fica logo depois do IMPORTAR, porque
    # a altura dele é a referência.
    api_keys_visible = False

    def build_api_key_icons(tamanho: int):
        return (
            self._make_api_key_visibility_icon(crossed=False, size=tamanho),
            self._make_api_key_visibility_icon(crossed=True, size=tamanho),
        )

    reveal_icon, hide_icon = build_api_key_icons(API_KEY_VISIBILITY_ICON_SIZE)

    def toggle_api_key_visibility():
        nonlocal api_keys_visible
        api_keys_visible = not api_keys_visible
        # `show=""` desliga a máscara do ttk.Entry (nunca `show=None`).
        for entry in api_key_entries:
            entry.configure(show="" if api_keys_visible else "*")
        eye_button.configure(image=hide_icon if api_keys_visible else reveal_icon)

    api_key_variables = {
        "g_ai_studio_api_key": ui.g_ai_studio_api_key_var,
        "grok_api_key": ui.grok_api_key_var,
        "deepseek_api_key": ui.deepseek_api_key_var,
        "deepgram_api_key": ui.deepgram_api_key_var,
        "assemblyai_api_key": ui.assemblyai_api_key_var,
        "elevenlabs_api_key": ui.elevenlabs_api_key_var,
        "metamuse_api_key": ui.metamuse_api_key_var,
        "alibaba_api_key": ui.alibaba_api_key_var,
        "imei_api_key": ui.imei_api_key_var,
    }
    api_key_import_labels = {
        "g_ai_studio_api_key": "G AI Studio",
        "grok_api_key": "xAI",
        "deepseek_api_key": "Deepseek",
        "deepgram_api_key": "Deepgram",
        "assemblyai_api_key": "AssemblyAI",
        "elevenlabs_api_key": "ElevenLabs",
        "metamuse_api_key": "Meta",
        "alibaba_api_key": "Alibaba",
        "imei_api_key": "ImeiCheck",
    }

    def import_api_keys():
        selected_path = filedialog.askopenfilename(
            parent=ui.win,
            title="Importar chaves API",
            filetypes=(
                ("Arquivos de texto", "*.txt"),
                ("Todos os arquivos", "*.*"),
            ),
        )
        if not selected_path:
            return
        try:
            try:
                content = Path(selected_path).read_text(encoding="utf-8-sig")
            except UnicodeDecodeError:
                content = Path(selected_path).read_text(encoding="cp1252")
        except OSError as exc:
            messagebox.showerror(
                "sig",
                f"Não foi possível ler o arquivo selecionado:\n{exc}",
                parent=ui.win,
            )
            return

        imported = {field: key for field, key in parse_api_keys_text(content).items()
                    if field in api_key_variables}
        if not imported:
            messagebox.showwarning(
                "Importar chaves API",
                "Nenhuma chave API reconhecida foi encontrada no arquivo.",
                parent=ui.win,
            )
            return

        for field_name, api_key in imported.items():
            api_key_variables[field_name].set(api_key)
        imported_labels = [
            api_key_import_labels[field_name]
            for field_name in imported
        ]
        messagebox.showinfo(
            "Importar chaves API",
            "Chaves importadas: "
            + ", ".join(imported_labels)
            + ".\n\nClique em Salvar para manter as alterações.",
            parent=ui.win,
        )

    import_button = ttk.Button(
        api_import_frame,
        text="IMPORTAR",
        command=import_api_keys,
    )
    import_button.pack(side=RIGHT)

    # Botão do olho à ESQUERDA do IMPORTAR, com um respiro entre os dois e com
    # a MESMA ALTURA do botão de texto (pedido do usuário).
    eye_button = ttk.Button(
        api_import_frame,
        image=reveal_icon,
        width=3,
        command=toggle_api_key_visibility,
    )
    eye_button.pack(side=RIGHT, padx=(0, API_KEY_EYE_GAP))
    # O ícone é o único componente deste botão, então a diferença de altura
    # para o IMPORTAR se corrige encolhendo o desenho. É medido na hora (e não
    # fixado) porque o padding do tema `clam` muda com o DPI da tela.
    ui.win.update_idletasks()
    sobra = eye_button.winfo_reqheight() - import_button.winfo_reqheight()
    if sobra > 0:
        ajustado = max(API_KEY_VISIBILITY_ICON_MIN_SIZE, API_KEY_VISIBILITY_ICON_SIZE - sobra)
        reveal_icon, hide_icon = build_api_key_icons(ajustado)
        eye_button.configure(image=hide_icon if api_keys_visible else reveal_icon)
    # O Tk não segura o PhotoImage sozinho: o atributo no botão mantém as
    # duas imagens vivas enquanto a janela existir (o toggle também as usa).
    eye_button.api_key_visibility_icons = (reveal_icon, hide_icon)
    create_tooltip(eye_button, "Mostrar ou esconder as chaves API.")
