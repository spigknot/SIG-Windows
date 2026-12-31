"""Janela, navegação, estilos e dimensionamento das Configurações."""
import tkinter as tk
from tkinter import BOTH, LEFT, Toplevel, ttk


class SettingsWindow:
    """Estado de uma única abertura. As seções compartilham variáveis Tk, não cópias."""


def normalize_settings_surface(widget):
    for child in widget.winfo_children():
        if isinstance(child, ttk.Label):
            child.configure(style="Settings.TLabel")
        elif isinstance(child, ttk.Checkbutton):
            child.configure(style="Settings.TCheckbutton")
        elif isinstance(child, ttk.Frame):
            child.configure(style="Settings.Inner.TFrame")
        normalize_settings_surface(child)


def create_window(self):
    ui = SettingsWindow()
    ui.win = Toplevel(self.root)
    # Mede o tamanho requisitado sem mapear a árvore parcial a cada layout intermediário.
    ui.win.withdraw()
    ui.win.title("Configurações")
    ui.win.resizable(False, False)
    ui.frame = ttk.Frame(ui.win, padding=18)
    ui.frame.pack(fill=BOTH, expand=True)
    ui.frame.columnconfigure(0, weight=1)
    ui.frame.columnconfigure(1, weight=1)
    ui.frame.rowconfigure(1, weight=1)

    settings_tab_bar = tk.Frame(ui.frame, background="#f4f7f6")
    settings_tab_bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
    settings_tab_content = ttk.Frame(ui.frame, style="Settings.TFrame")
    settings_tab_content.grid(row=1, column=0, columnspan=2, sticky="nsew")
    settings_tab_content.columnconfigure(0, weight=1)
    settings_tab_content.rowconfigure(0, weight=1)

    settings_tab_names = ("Modelos", "Policial", "Chaves API", "Prompts", "Avançado")
    settings_tab_buttons = {}
    settings_tab_pages = {}
    ui.settings_active_bg = "#ffffff"
    ui.settings_inactive_bg = "#d6d2c7"
    ui.settings_active_fg = "#10201f"
    ui.settings_inactive_fg = "#111111"
    ui.settings_tab_font = ("Segoe UI Semibold", 10)
    settings_tab_width = len("Chaves API") + 1

    for index, name in enumerate(settings_tab_names):
        settings_tab_pages[name] = ttk.Frame(settings_tab_content, style="Settings.TFrame")
        button = tk.Label(
            settings_tab_bar,
            text=name,
            width=settings_tab_width,
            height=1,
            borderwidth=1,
            relief="solid",
            font=ui.settings_tab_font,
            cursor="hand2",
        )
        settings_tab_buttons[name] = button
        button.pack(side=LEFT, padx=(0 if index == 0 else 4, 0))

    # Tamanho da janela: o `resizable(False, False)` já está aplicado quando a
    # janela é mapeada pela PRIMEIRA vez — e isso acontece no MEIO da
    # construção (a medição do botão de olho chama `win.update_idletasks` com
    # o conteúdo ainda parcial, ~1 linha por aba). Num PC onde o gerenciador
    # de janelas não aceitou o crescimento posterior, as Configurações
    # ficaram presas nesse tamanho mínimo (relatado em 13/09 num i5-8400, sem
    # nenhum erro no log). Fixar a geometria no tamanho da aba ATIVA depois
    # de montar torna o resultado determinístico em qualquer máquina.
    ui.janela_montada = {"pronta": False}

    def ajustar_janela_ao_conteudo() -> None:
        """Reaplica o tamanho NATURAL da janela (o do conteúdo da aba ativa).

        `geometry("")` devolve o dimensionamento ao pedido do Tk: a janela
        reassume o tamanho do conteúdo (em vez de ficar presa no tamanho do
        primeiro mapeamento) e o layout interno continua com as larguras
        naturais dos campos — fixar `WxH` explicitamente encolhia os campos
        de chave (medido: 462px -> 356px).
        """
        ui.win.update_idletasks()
        ui.win.geometry("")

    ui.resize = ajustar_janela_ao_conteudo

    ui.tab_builders = {}

    def select_settings_tab(name: str):
        build_tab = ui.tab_builders.get(name)
        if build_tab is not None:
            build_tab()
        for page in settings_tab_pages.values():
            page.pack_forget()
        settings_tab_pages[name].pack(fill=BOTH, expand=True)
        for tab_name, button in settings_tab_buttons.items():
            button.configure(
                background=ui.settings_active_bg if tab_name == name else ui.settings_inactive_bg,
                foreground=ui.settings_active_fg if tab_name == name else ui.settings_inactive_fg,
            )
        if ui.janela_montada["pronta"]:
            ui.resize()

    ui.select_tab = select_settings_tab

    for name, button in settings_tab_buttons.items():
        button.bind("<Button-1>", lambda _event, selected=name: ui.select_tab(selected))

    ui.models_tab = settings_tab_pages["Modelos"]
    ui.police_tab = settings_tab_pages["Policial"]
    ui.api_tab = settings_tab_pages["Chaves API"]
    ui.prompts_tab = settings_tab_pages["Prompts"]
    ui.advanced_tab = settings_tab_pages["Avançado"]
    ui.select_tab("Modelos")
    return ui


def show_window(self, ui, police_subtab):
    all_settings_sections = [
        section
        for column_sections in ui.columns
        for section in column_sections
    ] + [
        ui.police_frame,
        ui.api_models_frame,
        ui.api_imei_frame,
        ui.prompts_frame,
        ui.keywords_page,
    ]
    for section in all_settings_sections:
        normalize_settings_surface(section)

    def disable_settings_section(section):
        section.configure(style="Disabled.Settings.TLabelframe")

        def disable_children(widget):
            for child in widget.winfo_children():
                if isinstance(child, ttk.LabelFrame):
                    child.configure(style="Disabled.Settings.TLabelframe")
                elif isinstance(child, ttk.Label):
                    child.configure(style="Disabled.Settings.TLabel")
                elif isinstance(child, ttk.Checkbutton):
                    child.configure(state="disabled", style="Disabled.Settings.TCheckbutton")
                elif isinstance(child, (ttk.Entry, ttk.Combobox, ttk.Menubutton, ttk.Button)):
                    child.configure(state="disabled")
                elif isinstance(child, ttk.Frame):
                    child.configure(style="Disabled.Settings.TFrame")
                disable_children(child)

        disable_children(section)

    # A extração de partes está temporariamente fora do fluxo; a seção
    # permanece visível apenas para deixar claro que a opção está
    # indisponível, sem permitir alteração acidental.
    disable_settings_section(ui.extraction_frame)
    # Conteúdo completo: agora sim o tamanho da janela é fixado no conteúdo
    # da aba ativa (ver `ajustar_janela_ao_conteudo`).
    ui.janela_montada["pronta"] = True
    ui.win.transient(self.root)
    if police_subtab in ui.police_subtab_pages:
        ui.select_tab("Policial")
        ui.select_police(police_subtab)
    ui.win.deiconify()
    ui.resize()
    ui.win.grab_set()
    ui.win.wait_visibility()
    ui.win.update_idletasks()
    ui.win.focus()
