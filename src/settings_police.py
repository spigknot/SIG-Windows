"""Sub-abas Oitiva e Diárias, perfis e campos do policial."""
import tkinter as tk
from diarias_profiles_panel import DiariasProfilesPanel
from name_database import add_name_to_database, remove_name_from_database
from tkinter import BOTH, END, LEFT, StringVar, Toplevel, X, messagebox, ttk


def build_subtabs(self, ui):

    police_subtab_bar = ttk.Frame(ui.police_tab, style="Settings.Inner.TFrame")
    police_subtab_bar.pack(fill=X, pady=(0, 8))
    police_subtab_content = ttk.Frame(ui.police_tab, style="Settings.Inner.TFrame")
    police_subtab_content.pack(fill=BOTH, expand=True)
    ui.police_subtab_pages = {}
    police_subtab_buttons = {}
    for name in ("Oitiva", "Diárias"):
        ui.police_subtab_pages[name] = ttk.Frame(police_subtab_content, style="Settings.Inner.TFrame")
        button = tk.Label(
            police_subtab_bar, text=name, width=12, height=1, borderwidth=1,
            relief="solid", font=ui.settings_tab_font, cursor="hand2",
        )
        button.pack(side=LEFT, padx=(0 if not police_subtab_buttons else 4, 0))
        police_subtab_buttons[name] = button

    def select_police_subtab(name):
        for page in ui.police_subtab_pages.values():
            page.pack_forget()
        ui.police_subtab_pages[name].pack(fill=BOTH, expand=True)
        for label, button in police_subtab_buttons.items():
            button.configure(
                background=ui.settings_active_bg if label == name else ui.settings_inactive_bg,
                foreground=ui.settings_active_fg if label == name else ui.settings_inactive_fg,
            )
        if ui.janela_montada["pronta"]:
            ui.resize()

    ui.select_police = select_police_subtab

    for name, button in police_subtab_buttons.items():
        button.bind("<Button-1>", lambda _event, label=name: ui.select_police(label))
    ui.select_police("Oitiva")
    self.diarias_profiles_panel = None

    def build_diarias_profiles_panel():
        if self.diarias_profiles_panel is None:
            painel = DiariasProfilesPanel(
                ui.police_subtab_pages["Diárias"], ufesp_var=self.diarias_ufesp_var,
                on_change=self._on_diarias_profiles_changed,
                on_resize=lambda: ui.resize() if ui.janela_montada["pronta"] else None,
            )
            painel.on_edit_change = lambda: ui.cancel_button.configure(
                text="Voltar" if painel.editing else "Cancelar"
            )
            self.diarias_profiles_panel = ui.win.diarias_profiles_panel = painel
        return self.diarias_profiles_panel

    ui.tab_builders["Policial"] = build_diarias_profiles_panel
    # Expostos no diálogo para navegação e verificações da interface.
    ui.win.police_subtab_pages = ui.police_subtab_pages
    ui.win.police_subtab_buttons = police_subtab_buttons
    ui.win.diarias_profiles_panel = None

    ui.police_frame = ttk.LabelFrame(
        ui.police_subtab_pages["Oitiva"],
        text="Policial",
        padding=(12, 8),
        style="Settings.TLabelframe",
    )
    ui.police_frame.pack(fill=X, anchor="n")
    ui.police_frame.columnconfigure(0, minsize=170)
    ui.police_frame.columnconfigure(1, weight=1)


def build_fields(self, ui):
    ttk.Label(ui.police_frame, text="Nome").grid(
        row=0, column=0, sticky="w", pady=5, padx=(0, 12)
    )
    ttk.Entry(ui.police_frame, textvariable=ui.police_name_var, width=44).grid(
        row=0, column=1, sticky="ew", pady=5
    )
    ttk.Label(ui.police_frame, text="Cargo").grid(
        row=1, column=0, sticky="w", pady=5, padx=(0, 12)
    )
    ttk.Entry(ui.police_frame, textvariable=ui.police_role_var, width=44).grid(
        row=1, column=1, sticky="ew", pady=5
    )
    ttk.Label(ui.police_frame, text="Delegacia").grid(
        row=2, column=0, sticky="w", pady=5, padx=(0, 12)
    )
    ui.police_station_entry = ttk.Entry(
        ui.police_frame,
        textvariable=ui.police_station_var,
        width=44,
    )
    ui.police_station_entry.grid(row=2, column=1, sticky="ew", pady=5)

    def restore_station_placeholder(_event=None):
        if ui.police_station_entry.get().strip():
            return
        ui.police_station_entry.insert(0, "Ex: DEL.POL.TAGUAI")
        ui.police_station_entry.configure(foreground="#879491")
        ui.police_station_entry._placeholder_active = True

    def clear_station_placeholder(_event=None):
        if getattr(ui.police_station_entry, "_placeholder_active", False):
            ui.police_station_entry.delete(0, END)
            ui.police_station_entry.configure(foreground="#1d2b2a")
            ui.police_station_entry._placeholder_active = False

    ui.police_station_entry._placeholder_active = False
    ui.police_station_entry.bind("<FocusIn>", clear_station_placeholder, add="+")
    ui.police_station_entry.bind("<FocusOut>", restore_station_placeholder, add="+")
    restore_station_placeholder()

    ttk.Label(ui.police_frame, text="Delegado").grid(
        row=3, column=0, sticky="w", pady=5, padx=(0, 12)
    )
    ttk.Entry(ui.police_frame, textvariable=ui.police_delegate_var, width=44).grid(
        row=3, column=1, sticky="ew", pady=5
    )
    ttk.Label(ui.police_frame, text="Cidade").grid(
        row=4, column=0, sticky="w", pady=5, padx=(0, 12)
    )
    ui.police_city_entry = ttk.Entry(
        ui.police_frame,
        textvariable=ui.police_city_var,
        width=44,
    )
    ui.police_city_entry.grid(row=4, column=1, sticky="ew", pady=5)

    def restore_city_placeholder(_event=None):
        if ui.police_city_entry.get().strip():
            return
        ui.police_city_entry.insert(0, "Ex: TAGUAI")
        ui.police_city_entry.configure(foreground="#879491")
        ui.police_city_entry._placeholder_active = True

    def clear_city_placeholder(_event=None):
        if getattr(ui.police_city_entry, "_placeholder_active", False):
            ui.police_city_entry.delete(0, END)
            ui.police_city_entry.configure(foreground="#1d2b2a")
            ui.police_city_entry._placeholder_active = False

    ui.police_city_entry._placeholder_active = False
    ui.police_city_entry.bind("<FocusIn>", clear_city_placeholder, add="+")
    ui.police_city_entry.bind("<FocusOut>", restore_city_placeholder, add="+")
    restore_city_placeholder()

    def edit_part_name(add: bool):
        dialog = Toplevel(ui.win)
        dialog.title("Adicionar nome à base" if add else "Remover nome da base")
        dialog.resizable(False, False)
        dialog.transient(ui.win)
        dialog.grab_set()
        dialog_frame = ttk.Frame(dialog, padding=16)
        dialog_frame.pack(fill=BOTH, expand=True)
        ttk.Label(
            dialog_frame,
            text="A base é usada quando a opção Base de nomes está selecionada.",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        name_var = StringVar(master=self.root)
        entry = ttk.Entry(dialog_frame, textvariable=name_var, width=38)
        entry.grid(row=1, column=0, columnspan=2, sticky="ew")
        entry.focus_set()
        dialog_buttons = ttk.Frame(dialog_frame)
        dialog_buttons.grid(row=2, column=0, columnspan=2, sticky="e", pady=(12, 0))

        def confirm_edit():
            changed = add_name_to_database(name_var.get()) if add else remove_name_from_database(name_var.get())
            if changed:
                messagebox.showinfo("sig", "Nome adicionado à base." if add else "Nome removido da base.", parent=dialog)
                dialog.destroy()
            else:
                messagebox.showerror(
                    "sig",
                    "O nome já existe na base." if add else "Nome não encontrado na base.",
                    parent=dialog,
                )

        ttk.Button(dialog_buttons, text="Cancelar", command=dialog.destroy).pack(side=LEFT, padx=(0, 8))
        ttk.Button(dialog_buttons, text="Adicionar" if add else "Remover", command=confirm_edit).pack(side=LEFT)
        dialog.bind("<Return>", lambda _event: confirm_edit())
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
