"""Paralelismo e edição de perfis de palavras-chave."""
from app_env import default_parallelism, physical_cpu_count, vad_parallel_options
from stt_provider_rules import (
    DEFAULT_KEYWORD_PROFILE_NAME,
    MAX_KEYWORD_PROFILES,
    MAX_STT_KEYWORDS,
    MAX_STT_KEYWORD_LENGTH,
    keyword_profiles,
    keywords_for_provider,
    keywords_selector_label,
)
from tkinter import BOTH, IntVar, LEFT, StringVar, Toplevel, X, Y, messagebox, ttk
from ui_widgets import (
    NodeSlider,
    create_info_marker,
    describe_parallel_values,
    describe_step_values,
    nearest_value,
    parallel_values,
    step_values,
    workable_step,
)


def build_parallelism(self, ui):
    # NÚCLEOS físicos (não threads): num Xeon 18c/36t o `os.cpu_count()`
    # devolve 36 e a escala 1..n sairia 1..36 — o usuário define a escala
    # pelos núcleos (18).
    cpu_count = max(1, physical_cpu_count())
    # Valor padrão das duas slidebars: metade dos núcleos da CPU (n/2),
    # com arredondamento inteligente para números ímpares.
    default_parallel = default_parallelism(cpu_count)

    def parallel_scale(
        row: int,
        label: str,
        variable: IntVar,
        valores: list[int],
        help_text: str,
    ):
        # Slider de NÓS (mesmo visual do TurboCore): um nó por opção, então o
        # valor salvo é encaixado no nó mais próximo.
        maximum = valores[-1]
        if not (1 <= variable.get() <= maximum):
            variable.set(nearest_value(default_parallel, valores))
        else:
            variable.set(nearest_value(variable.get(), valores))
        ttk.Label(ui.parallel_frame, text=label).grid(
            row=row, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        value_label = ttk.Label(ui.parallel_frame, text=str(variable.get()), width=4)
        value_label.grid(row=row, column=2, sticky="w", pady=5, padx=(8, 0))

        def on_scale(value: str):
            try:
                selected = int(round(float(str(value).replace(",", "."))))
            except (TypeError, ValueError):
                selected = variable.get()
            selected = nearest_value(selected, valores)
            variable.set(selected)
            value_label.configure(text=str(selected))

        scale = NodeSlider(
            ui.parallel_frame,
            values=valores,
            # Um nó a cada ~12px para os círculos não se encostarem. O teto
            # de 288px é MEDIDO: até ele a aba Avançado fica com 482px de
            # largura, igual à aba Modelos — quem dita o tamanho da janela
            # (518) é a maior aba, então o slider não pode passar disso ou a
            # janela cresceria ao clicar em Avançado (regressão de 10/09).
            length=max(170, min(288, 12 * len(valores))),
            command=on_scale,
        )
        scale.set(variable.get())
        scale.grid(row=row, column=1, sticky="ew", pady=5)

        help_button = create_info_marker(ui.parallel_frame, label, help_text)
        help_button.grid(row=row, column=3, sticky="w", pady=5, padx=(8, 0))
        return scale

    # Conversões: as opções da máquina são 1, 2, 3, ..., n, 3n/2, 2n, 5n/2,
    # 3n, 7n/2, 4n (n + 6 opções) — ver `parallel_values`.
    conv_valores = parallel_values(cpu_count)
    conv_max = conv_valores[-1]
    conv_help = (
        "Recomendado: metade dos núcleos da CPU (n/2).\n\n"
        f"{describe_parallel_values(conv_valores, cpu_count)}\n\n"
        "Cada conversão FFmpeg usa bastante CPU e leitura/escrita de disco. "
        "Paralelismo alto demais disputa recursos com o resto do sistema "
        "(e com a transcrição, quando roda em sequência), podendo até "
        "diminuir a velocidade total em vez de aumentar. "
        "Metade dos núcleos mantém a máquina responsiva e a conversão eficiente."
    )
    parallel_scale(0, "Conversões", ui.conv_var, conv_valores, conv_help)

    # Requisições: passo de 2 em 2, até 16 (regra do usuário de 31/08 — o
    # gargalo é a rede, não a CPU; a regra nova das opções vale só para as
    # Conversões até o usuário pedir o contrário).
    req_max = 16
    req_step = workable_step(2, req_max)
    req_valores = step_values(req_step, req_max)
    req_help = (
        "Recomendado: metade dos núcleos da CPU (n/2).\n\n"
        f"{describe_step_values(req_valores, req_step)}\n\n"
        "Cada requisição de transcrição envia áudio e espera a resposta "
        "do servidor — o gargalo é a rede e o servidor, não a CPU local. "
        "Paralelismo alto demais satura a conexão e pode causar timeouts "
        "ou respostas instáveis. Metade dos núcleos dá o melhor equilíbrio "
        "entre velocidade e estabilidade."
    )
    parallel_scale(1, "Requisições", ui.req_var, req_valores, req_help)

    # VAD: TODOS os inteiros de 1 até n núcleos físicos (regra do usuário,
    # 13/09) — o VAD roda em processos separados e cada um usa UM núcleo,
    # então o valor é literalmente quantos núcleos o VAD ocupa.
    vad_valores = vad_parallel_options(cpu_count)
    vad_help = (
        "Recomendado: metade dos núcleos da CPU (n/2).\n\n"
        f"{len(vad_valores)} opções: 1, 2, 3, ..., {vad_valores[-1]} "
        f"(n = {cpu_count} núcleos físicos desta máquina).\n\n"
        "O VAD (Silero/WebRTC) é o único estágio que não paraleliza sozinho: "
        "ele roda em processos separados e cada processo usa UM núcleo — este "
        "número é quantos núcleos o VAD ocupa. Com 1, a fila é processada "
        "arquivo por arquivo (como sempre foi). Os arquivos são divididos "
        "entre os processos pelo tamanho, então o tempo total é o do ramo "
        "mais pesado; acima de metade dos núcleos o ganho costuma achatar "
        "(o disco passa a ser o gargalo)."
    )
    parallel_scale(2, "VAD", ui.vad_var, vad_valores, vad_help)


def build_keywords(self, ui):
    # PERFIS: o usuário mantém várias listas nomeadas e escolhe a ativa nos
    # seletores "Keywords" das telas de Transcrição e Ocorrência. Cada
    # modelo continua montando o próprio parâmetro na requisição.
    ui.keywords_page = ttk.LabelFrame(
        ui.advanced_tab,
        text="Keywords",
        padding=(12, 8),
        style="Settings.TLabelframe",
    )
    ui.keywords_page.pack(fill=X, anchor="n", pady=(8, 0))
    ui.keywords_profiles_edit: dict[str, list[str]] = {
        nome: list(termos)
        for nome, termos in keyword_profiles(self.settings).items()
    }
    keywords_hint_var = StringVar(master=self.root)
    keywords_profile_var = StringVar(master=self.root)
    keywords_profile_combo: ttk.Combobox | None = None

    def current_profile_name() -> str:
        return keywords_profile_var.get().strip()

    def current_items() -> list[str]:
        return ui.keywords_profiles_edit.get(current_profile_name(), [])

    def set_current_items(termos: list[str]) -> None:
        nome = current_profile_name()
        if nome:
            ui.keywords_profiles_edit[nome] = termos

    def keywords_hint() -> str:
        """Resumo HONESTO do que cada modelo vai receber (sem truncar calado)."""
        if not ui.keywords_profiles_edit:
            return (
                "Nenhum perfil criado. Clique em \"+ Perfil\" para nomear e "
                "cadastrar termos — sem perfil ativo os modelos transcrevem sem viés."
            )
        nome = current_profile_name()
        if not nome:
            return "Nenhum perfil selecionado acima."
        termos = current_items()
        if not termos:
            return f"O perfil \"{nome}\" está vazio — os modelos transcrevem sem viés."
        ativo = keywords_selector_label(self.settings)
        marca = " (EM USO nas telas)" if nome == ativo else ""
        base = {"stt_keyword_profiles": {nome: list(termos)}, "stt_keyword_profile": nome}
        total = len(termos)
        deepgram = len(keywords_for_provider(base, "deepgram"))
        if deepgram < total:
            return (
                f"Perfil \"{nome}\"{marca}: {total} termos. O Deepgram recebe só os "
                f"primeiros {deepgram} (teto de 500 tokens); os demais modelos recebem "
                f"os {total}. Mantenha os principais no topo — clique em ? para os limites."
            )
        return (
            f"Perfil \"{nome}\"{marca}: {total} de {MAX_STT_KEYWORDS} termos — todos os "
            f"modelos recebem os {total}, com até {MAX_STT_KEYWORD_LENGTH} caracteres "
            "cada. Clique em ? para os limites de cada modelo."
        )

    # Botões dos perfis ACIMA do seletor (o usuário pediu nesta ordem:
    # primeiro as ações, depois o seletor de qual perfil está em edição).
    keywords_profiles_bar = ttk.Frame(ui.keywords_page, style="Settings.Inner.TFrame")
    keywords_profiles_bar.pack(fill=X, pady=(0, 8))

    keywords_profile_row = ttk.Frame(ui.keywords_page, style="Settings.Inner.TFrame")
    keywords_profile_row.pack(fill=X, pady=(0, 8))
    ttk.Label(keywords_profile_row, text="Perfil:", style="Settings.TLabel").pack(side=LEFT)
    keywords_profile_combo = ttk.Combobox(
        keywords_profile_row,
        textvariable=keywords_profile_var,
        state="readonly",
        width=24,
    )
    keywords_profile_combo.pack(side=LEFT, padx=(6, 0))
    # "?" no fim da linha: limites reais por modelo e aviso de falso
    # positivo (mesmo marcador discreto usado no VAD).
    self._make_help_marker(keywords_profile_row, "Keywords", self._keywords_help_text).pack(
        side=LEFT, padx=(10, 0))

    keywords_entry_row = ttk.Frame(ui.keywords_page, style="Settings.Inner.TFrame")
    keywords_entry_row.pack(fill=X, pady=(0, 10))
    keyword_entry_var = StringVar(master=self.root)
    keyword_entry = ttk.Entry(keywords_entry_row, textvariable=keyword_entry_var, width=40)
    keyword_entry.pack(side=LEFT)

    keywords_table_frame = ttk.Frame(ui.keywords_page, style="Settings.Inner.TFrame")
    keywords_table_frame.pack(fill=X, anchor="w")
    keywords_tree = ttk.Treeview(
        keywords_table_frame,
        columns=("ordem", "palavra"),
        show="headings",
        height=8,
        selectmode="browse",
    )
    keywords_tree.heading("ordem", text="N\u00ba")
    keywords_tree.heading("palavra", text="Keyword")
    keywords_tree.column("ordem", width=44, anchor="center", stretch=False)
    # Largura da coluna escolhida para a janela de Configurações voltar ao
    # tamanho inicial com a aba Avançado ativa (a tabela é a parte principal
    # desta seção e é ela que define a largura mínima).
    keywords_tree.column("palavra", width=392, anchor="w")
    keywords_scroll = ttk.Scrollbar(
        keywords_table_frame, orient="vertical", command=keywords_tree.yview
    )
    keywords_tree.configure(yscrollcommand=keywords_scroll.set)
    keywords_tree.pack(side=LEFT)
    keywords_scroll.pack(side=LEFT, fill=Y)

    def refresh_profile_combo(selecionar: str | None = None):
        nomes = list(ui.keywords_profiles_edit)
        if keywords_profile_combo is not None:
            keywords_profile_combo.configure(values=nomes)
        alvo = selecionar if selecionar is not None else current_profile_name()
        if alvo not in nomes:
            alvo = nomes[0] if nomes else ""
        keywords_profile_var.set(alvo)
        refresh_keywords_table()

    def novo_perfil_nome_sugerido() -> str:
        base = DEFAULT_KEYWORD_PROFILE_NAME
        nome = base
        numero = 1
        while nome in ui.keywords_profiles_edit:
            numero += 1
            nome = f"Lista {numero}"
        return nome

    def abrir_dialogo_nome(titulo: str, inicial: str, rotulo_ok: str, ao_confirmar):
        """Diálogo simples de nome (usado no '+ Perfil' e no Renomear)."""
        janela = Toplevel(ui.win)
        janela.title(titulo)
        janela.configure(background="#f4f7f6")
        janela.resizable(False, False)
        janela.transient(ui.win)
        quadro = ttk.Frame(janela, padding=12)
        quadro.pack(fill=BOTH, expand=True)
        entrada = ttk.Entry(quadro, width=34)
        entrada.insert(0, inicial)
        entrada.pack(fill=X, pady=(0, 8))
        ttk.Label(
            quadro,
            text=(
                "O nome aparece no seletor \"Keywords:\" das telas de Transcrição "
                "e Ocorrência.\nO perfil é salvo com os termos que você adicionar."
            ),
            justify="left",
        ).pack(anchor="w", pady=(0, 8))

        def aplicar():
            novo = entrada.get().strip()
            if not novo:
                messagebox.showinfo("Keywords", "Digite um nome para o perfil.", parent=janela)
                return
            if ao_confirmar(novo):
                janela.destroy()

        botoes_nome = ttk.Frame(quadro)
        botoes_nome.pack(fill=X)
        ttk.Button(botoes_nome, text="Cancelar", command=janela.destroy).pack(
            side=LEFT, padx=(0, 8)
        )
        ttk.Button(botoes_nome, text=rotulo_ok, command=aplicar).pack(side=LEFT)
        entrada.bind("<Return>", lambda _event: aplicar())
        janela.grab_set()
        entrada.focus_set()
        entrada.select_range(0, "end")

    def new_profile():
        """+ Perfil: cria um perfil com o nome escolhido pelo usuário."""
        if len(ui.keywords_profiles_edit) >= MAX_KEYWORD_PROFILES:
            messagebox.showinfo(
                "Keywords",
                f"O máximo é {MAX_KEYWORD_PROFILES} perfis.",
                parent=ui.win,
            )
            return

        def criar(novo: str) -> bool:
            if novo in ui.keywords_profiles_edit:
                messagebox.showinfo(
                    "Keywords", f'Já existe o perfil "{novo}".', parent=ui.win
                )
                return False
            ui.keywords_profiles_edit[novo] = []
            refresh_profile_combo(selecionar=novo)
            keyword_entry.focus_set()
            return True

        abrir_dialogo_nome("Novo perfil", novo_perfil_nome_sugerido(), "Criar", criar)

    def rename_profile():
        nome = current_profile_name()
        if not nome:
            messagebox.showinfo("Keywords", "Crie ou selecione um perfil primeiro.", parent=ui.win)
            return

        def renomear(novo: str) -> bool:
            if novo != nome and novo in ui.keywords_profiles_edit:
                messagebox.showinfo(
                    "Keywords", f'Já existe o perfil "{novo}".', parent=ui.win
                )
                return False
            if novo == nome:
                return True
            termos = ui.keywords_profiles_edit.pop(nome)
            # Preserva a ordem da lista renomeada.
            reordenado = {novo: termos}
            reordenado.update(ui.keywords_profiles_edit)
            ui.keywords_profiles_edit.clear()
            ui.keywords_profiles_edit.update(reordenado)
            if str(self.settings.get("stt_keyword_profile") or "").strip() == nome:
                self.settings["stt_keyword_profile"] = novo
            refresh_profile_combo(selecionar=novo)
            return True

        abrir_dialogo_nome("Renomear perfil", nome, "Renomear", renomear)

    def delete_profile():
        nome = current_profile_name()
        if not nome:
            messagebox.showinfo("Keywords", "Crie ou selecione um perfil primeiro.", parent=ui.win)
            return
        if not messagebox.askyesno(
            "Excluir perfil",
            f'Excluir o perfil "{nome}" com {len(ui.keywords_profiles_edit.get(nome, []))} termo(s)?',
            parent=ui.win,
        ):
            return
        ui.keywords_profiles_edit.pop(nome, None)
        if str(self.settings.get("stt_keyword_profile") or "").strip() == nome:
            self.settings["stt_keyword_profile"] = ""     # era o ativo: desliga
        refresh_profile_combo()

    ttk.Button(
        keywords_profiles_bar,
        text="+ Perfil",
        command=new_profile,
    ).pack(side=LEFT)
    ttk.Button(
        keywords_profiles_bar,
        text="Renomear",
        command=rename_profile,
    ).pack(side=LEFT, padx=(6, 0))
    ttk.Button(
        keywords_profiles_bar,
        text="Excluir",
        command=delete_profile,
    ).pack(side=LEFT, padx=(6, 0))

    def refresh_keywords_table(select_index: int | None = None):
        keywords_tree.delete(*keywords_tree.get_children())
        termos = current_items()
        for index, term in enumerate(termos, start=1):
            keywords_tree.insert("", "end", iid=str(index), values=(index, term))
        if select_index is not None and 1 <= select_index <= len(termos):
            keywords_tree.selection_set(str(select_index))
            keywords_tree.see(str(select_index))
        keywords_hint_var.set(keywords_hint())

    def add_keyword():
        if not current_profile_name():
            messagebox.showinfo(
                "Keywords",
                "Crie um perfil primeiro (botão \"+ Perfil\").",
                parent=ui.win,
            )
            return
        term = keyword_entry_var.get().strip()
        if not term:
            messagebox.showinfo("Keywords", "Digite a palavra antes de adicionar.", parent=ui.win)
            return
        if len(term) > MAX_STT_KEYWORD_LENGTH:
            messagebox.showinfo(
                "Keywords",
                f"Cada keyword pode ter no máximo {MAX_STT_KEYWORD_LENGTH} caracteres.\n\n"
                "Esse é o limite do WebSocket (ElevenLabs e Meta Muse Voice), que é "
                "menor que o do REST — usar o menor garante que o termo funcione "
                "também na Ocorrência.",
                parent=ui.win,
            )
            return
        termos = current_items()
        if any(existing.casefold() == term.casefold() for existing in termos):
            messagebox.showinfo("Keywords", f'"{term}" já está nesta lista.', parent=ui.win)
            return
        if len(termos) >= MAX_STT_KEYWORDS:
            messagebox.showinfo(
                "Keywords",
                f"A lista já tem o máximo de {MAX_STT_KEYWORDS} keywords.",
                parent=ui.win,
            )
            return
        set_current_items(termos + [term])
        keyword_entry_var.set("")
        refresh_keywords_table(select_index=len(termos) + 1)
        keyword_entry.focus_set()

    def remove_keyword():
        selection = keywords_tree.selection()
        if not selection:
            messagebox.showinfo(
                "Keywords",
                "Selecione na tabela a keyword que deseja excluir.",
                parent=ui.win,
            )
            return
        index = int(str(selection[0])) - 1
        termos = current_items()
        if not (0 <= index < len(termos)):
            return
        term = termos[index]
        if not messagebox.askyesno(
            "Excluir keyword",
            f'Excluir a keyword "{term}"?',
            parent=ui.win,
        ):
            return
        set_current_items([t for pos, t in enumerate(termos) if pos != index])
        refresh_keywords_table(select_index=min(index + 1, len(termos) - 1))

    add_keyword_button = ttk.Button(
        keywords_entry_row,
        text="+",
        width=3,
        style="KeywordAdd.TButton",
        command=add_keyword,
    )
    add_keyword_button.pack(side=LEFT, padx=(8, 0))
    keyword_entry.bind("<Return>", lambda _event: add_keyword())

    keywords_actions = ttk.Frame(ui.keywords_page, style="Settings.Inner.TFrame")
    keywords_actions.pack(fill=X, anchor="w", pady=(10, 0))
    ttk.Button(
        keywords_actions,
        text="\u2212",
        width=3,
        style="KeywordRemove.TButton",
        command=remove_keyword,
    ).pack(side=LEFT)
    ttk.Label(
        keywords_actions,
        text=(
            "Selecione um item e clique em \u2212 para excluir.\n"
            "O perfil em edição é o escolhido em \"Perfil\".\n"
            "Clique em Salvar para manter."
        ),
        style="Muted.TLabel",
        justify="left",
    ).pack(side=LEFT, padx=(12, 0))
    ttk.Label(
        ui.keywords_page,
        textvariable=keywords_hint_var,
        style="Muted.TLabel",
        wraplength=420,
        justify="left",
    ).pack(anchor="w", pady=(8, 0))
    refresh_profile_combo()
