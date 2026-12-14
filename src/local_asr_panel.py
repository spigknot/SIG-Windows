"""Modal "Modelos locais" das Configurações (área A — somente UI Tk).

Responsabilidade única: apresentar os cartões dos modelos de ASR local
(offline/streaming), conduzir o fluxo Baixar → Instalar → Excluir arquivos e
rodar o benchmark de 10 s com "Aplicar recomendação". Toda rede/inferência
vive em ``local_asr_store``/``local_asr_engine``; aqui só há widgets, threads
de apoio e callbacks para a janela de Configurações.
"""
from __future__ import annotations

import math
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from app_env import default_local_asr_threads, max_local_asr_threads, physical_cpu_count, system_memory_gb
from ui_widgets import NodeSlider
from local_asr_engine import (
    LOCAL_ASR_SERVER_BY_MODEL_ID,
    ideal_threads_by_model,
    run_local_asr_benchmark,
)
from local_asr_benchmark_history import (
    current_benchmark_hardware,
    format_history_timestamp,
    hardware_compatible,
    load_benchmark_history,
    record_benchmark_result,
)
from local_asr_store import (
    LOCAL_ASR_CATALOG,
    delete_model_files,
    download_model,
    ensure_benchmark_audio,
    get_model_status,
    install_model,
    installed_model_ids,
    refresh_manifest_cache_if_stale,
)

# Rótulos de estado dos cartões, alinhados ao Android
# (LocalAsrModelsActivity.applyStates); "Pausado" é montado com o tamanho
# que falta e por isso não entra aqui.
STATUS_LABELS = {
    "not_downloaded": "Não instalado",
    "downloaded": "Baixado — toque em Instalar",
    "installed": "Instalado",
    "downloading": "Baixando…",
    "installing": "Instalando…",
    "deleting": "Excluindo…",
}


def _fmt_mb(num_bytes) -> str:
    valor = float(num_bytes) / (1024 * 1024)
    return ("%.1f" % valor).replace(".", ",")


def _fmt_mb_int(mb) -> str:
    """MB inteiro com separador de milhar pt-BR (2444 -> '2.444')."""
    return f"{int(round(float(mb))):,}".replace(",", ".")


def _fmt_size(num_bytes) -> str:
    """Tamanho decimal coerente com Prós/Contras (~671 MB, ~2,44 GB)."""
    try:
        total = float(num_bytes)
    except (TypeError, ValueError):
        total = 0.0
    if total < 0:
        total = 0.0
    mb_decimal = total / 1_000_000.0
    if mb_decimal >= 1000:
        gb_decimal = total / 1_000_000_000.0
        return ("%.2f" % gb_decimal).replace(".", ",") + " GB"
    return ("%.0f" % mb_decimal).replace(".", ",") + " MB"


def _fmt_elapsed(seconds) -> str:
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        total = 0
    total = max(0, total)
    horas, resto = divmod(total, 3600)
    minutos, segundos = divmod(resto, 60)
    if horas:
        return f"{horas:02d}:{minutos:02d}:{segundos:02d}"
    return f"{minutos:02d}:{segundos:02d}"


# Registro global de jobs por modelo: impede duplicar a operação do mesmo
# modelo ao reabrir o modal antes do worker anterior terminar. O worker
# libera no ``finally`` (sem Tk); o diálogo novo adota a entrada e exibe
# o estado real em vez de iniciar um segundo worker.
_ACTIVE_MODEL_JOBS: dict[str, dict] = {}
_ACTIVE_JOBS_LOCK = threading.Lock()

# Intervalo do dreno da fila UI (agendado somente na UI thread).
_UI_DRAIN_MS = 50


def _claim_job(model_id: str, job: dict) -> bool:
    """Registra globalmente; False se já houver job ativo no modelo."""
    with _ACTIVE_JOBS_LOCK:
        if model_id in _ACTIVE_MODEL_JOBS:
            return False
        _ACTIVE_MODEL_JOBS[model_id] = job
        return True


def _release_job(model_id: str, job: dict) -> None:
    """Libera o registro global (somente se for o mesmo objeto). Sem Tk."""
    with _ACTIVE_JOBS_LOCK:
        if _ACTIVE_MODEL_JOBS.get(model_id) is job:
            del _ACTIVE_MODEL_JOBS[model_id]


def _active_job(model_id: str) -> dict | None:
    with _ACTIVE_JOBS_LOCK:
        return _ACTIVE_MODEL_JOBS.get(model_id)


# Benchmark compartilhado por raiz: impede dois testes simultâneos sobre o
# mesmo diretório ao fechar/reabrir o modal. O worker libera no ``finally``
# (sem Tk); o diálogo novo adota o cancelamento e o resultado.
_ACTIVE_BENCHMARKS: dict[str, dict] = {}


def _bench_key(root_dir) -> str:
    if root_dir is None:
        return "<default>"
    try:
        return os.path.normcase(os.path.abspath(os.fspath(root_dir)))
    except Exception:
        return str(root_dir)


def _benchmark_claim(key: str, info: dict) -> bool:
    """Registra o benchmark; False se já houver um ativo nesta raiz."""
    with _ACTIVE_JOBS_LOCK:
        if key in _ACTIVE_BENCHMARKS:
            return False
        _ACTIVE_BENCHMARKS[key] = info
        return True


def _benchmark_release(key: str, info: dict) -> None:
    """Libera o registro (somente se for o mesmo objeto). Sem Tk."""
    with _ACTIVE_JOBS_LOCK:
        if _ACTIVE_BENCHMARKS.get(key) is info:
            del _ACTIVE_BENCHMARKS[key]


def _active_benchmark(key: str) -> dict | None:
    with _ACTIVE_JOBS_LOCK:
        return _ACTIVE_BENCHMARKS.get(key)


class LocalAsrDialog(tk.Toplevel):
    def __init__(self, parent, *, category: str, on_models_changed,
                 on_apply_recommendation, root_dir=None, get_threads=None,
                 on_threads_changed=None, on_apply_recommendations=None):
        super().__init__(parent)
        # Estilos locais com o fundo da superfície dos cartões/LabelFrames:
        # o Muted.TLabel global (#f4f7f6) desenhava quadros claros atrás dos
        # textos dentro do modal.
        _style = ttk.Style(self)
        _surface = (_style.lookup("Settings.TLabelframe", "background")
                    or _style.lookup("TLabelframe", "background")
                    or "#f4f7f6")
        _style.configure("LocalAsrTitle.TLabel", background=_surface,
                         foreground="#1d2b2a", font=("Segoe UI", 10, "bold"))
        _style.configure("LocalAsrMuted.TLabel", background=_surface,
                         foreground="#667371", font=("Segoe UI", 9))
        _style.configure("LocalAsrMeta.TLabel", background=_surface,
                         foreground="#1d2b2a", font=("Segoe UI", 9, "bold"))
        self._thread_values = {}
        self._thread_buttons = {}
        self._threads_popup = None
        self._read_threads = get_threads or (
            lambda model_id: self._thread_values.get(model_id, default_local_asr_threads()))
        self._save_threads = on_threads_changed or self._thread_values.__setitem__
        self.category = category
        self.on_models_changed = on_models_changed or (lambda: None)
        self.on_apply_recommendation = on_apply_recommendation or (lambda *_: None)
        self._on_apply_recommendations = on_apply_recommendations
        self.root_dir = root_dir
        self.cards: dict[str, dict] = {}
        self.recommendation: dict | None = None
        self._jobs: dict[str, dict] = {}
        self._bench_key = _bench_key(root_dir)
        self._benchmark_running = False
        self._benchmark_cancel = threading.Event()
        self._benchmark_info: dict | None = None
        self._benchmark_valid_results: list[dict] = []
        self._benchmark_failures: list[dict] = []
        self._recommendation_valid = False
        self._benchmark_elapsed_seconds: float | None = None
        self._benchmark_from_history = False
        self._destroyed = False
        # Fila UI: workers apenas enfileiram (sem nenhuma chamada Tk);
        # o dreno abaixo roda exclusivamente na UI thread via ``after``.
        self._ui_queue: queue.Queue = queue.Queue()
        self._ui_timer = None

        titulo = (
            "Modelos locais — REST / offline"
            if category == "offline" else "Modelos locais — Streaming / WebSocket"
        )
        self.title(titulo)
        self.configure(background="#f4f7f6")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        viewport = ttk.Frame(self, style="Settings.TFrame")
        viewport.pack(fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(viewport, highlightthickness=0, background="#f4f7f6")
        canvas.grid(row=0, column=0)
        sy = self.content_scroll_y = ttk.Scrollbar(viewport, command=canvas.yview)
        sx = self.content_scroll_x = ttk.Scrollbar(viewport, orient="horizontal", command=canvas.xview)
        canvas.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        frame = ttk.Frame(canvas, padding=14, style="Settings.TFrame")
        canvas.create_window(0, 0, window=frame, anchor="nw")
        max_width = self.winfo_screenwidth() - 20 - sy.winfo_reqwidth()
        max_height = self.winfo_screenheight() - 80 - sx.winfo_reqheight()

        def fit_content(event):
            height = max(1, max_height - close_button.winfo_reqheight() - 10)
            canvas.configure(width=min(max_width, event.width), height=min(height, event.height),
                             scrollregion=(0, 0, event.width, event.height))
            if event.height > height:
                sy.grid(row=0, column=1, sticky="ns")
            else:
                sy.grid_remove()
            if event.width > max_width:
                sx.grid(row=1, column=0, sticky="ew")
            else:
                sx.grid_remove()

        close_button = ttk.Button(self, text="Fechar", command=self._on_close)
        frame.bind("<Configure>", fit_content)
        frame.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=0)
        self.content_frame = frame
        self.cards_frame = ttk.Frame(frame, style="Settings.Inner.TFrame")
        self.cards_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        total_ram, _avail = system_memory_gb()
        ttk.Label(
            self.cards_frame,
            text=(
                f"Núcleos físicos: {physical_cpu_count()} · "
                f"RAM total: {total_ram:.0f} GB"
            ),
            style="Settings.TLabel",
        ).pack(anchor="w")

        self.model_ids = [
            model_id for model_id, entry in LOCAL_ASR_CATALOG.items()
            if entry["category"] == category
        ]
        for model_id in self.model_ids:
            self._build_card(self.cards_frame, model_id)

        perf = ttk.LabelFrame(
            frame, text="Benchmark", padding=(10, 8),
            style="Settings.TLabelframe",
        )
        self.benchmark_section = perf
        perf.grid(row=0, column=1, sticky="nsew")
        self.benchmark_button = ttk.Button(
            perf, text="Benchmark", command=self._start_benchmark
        )
        self.benchmark_button.pack(anchor="w")
        self.benchmark_status_var = tk.StringVar(master=self, value="")
        ttk.Label(
            perf, textvariable=self.benchmark_status_var,
            style="LocalAsrMuted.TLabel",
        ).pack(anchor="w", pady=(4, 0))
        self.benchmark_var = tk.StringVar(master=self, value="")
        ttk.Label(
            perf, textvariable=self.benchmark_var, style="LocalAsrMuted.TLabel",
            wraplength=390, justify="left",
        ).pack(anchor="w", pady=(6, 0))
        # Grade da recomendação: nome | -> | n threads em colunas grid —
        # a coluna do valor começa sempre na mesma posição (espaços em
        # fonte proporcional não alinham).
        self.benchmark_recommendation_frame = ttk.Frame(
            perf, style="Settings.Inner.TFrame")
        self.benchmark_recommendation_frame.pack(anchor="w", pady=(2, 0))
        self._bench_bar_rows: dict[str, tuple] = {}
        self.benchmark_models_frame = ttk.Frame(
            perf, style="Settings.Inner.TFrame"
        )
        self.benchmark_models_frame.pack(fill=tk.X, pady=(4, 0))

        self.benchmark_results_frame = ttk.Frame(
            perf, style="Settings.Inner.TFrame")
        self.benchmark_results_frame.pack(fill=tk.X, pady=(6, 0))
        if category == "streaming":
            colunas = ("modelo", "threads", "velocidade", "rtf", "p95",
                       "prazo")
            titulos = {"modelo": "Modelo", "threads": "Threads",
                       "velocidade": "Velocidade", "rtf": "RTF",
                       "p95": "p95", "prazo": "No prazo"}
            larguras = {"modelo": 112, "threads": 48, "velocidade": 62,
                        "rtf": 55, "p95": 62, "prazo": 58}
        else:
            colunas = ("modelo", "threads", "velocidade", "rtf")
            titulos = {"modelo": "Modelo", "threads": "Threads",
                       "velocidade": "Velocidade", "rtf": "RTF"}
            larguras = {"modelo": 150, "threads": 70, "velocidade": 90,
                        "rtf": 80}
        self.benchmark_results = ttk.Treeview(
            self.benchmark_results_frame, columns=colunas,
            show="headings", height=8, selectmode="none")
        for coluna in colunas:
            self.benchmark_results.heading(coluna, text=titulos[coluna])
            self.benchmark_results.column(
                coluna, width=larguras[coluna], stretch=False,
                anchor="center" if coluna != "modelo" else "w")
        self.benchmark_results_scroll = ttk.Scrollbar(
            self.benchmark_results_frame, orient="vertical",
            command=self.benchmark_results.yview)
        self.benchmark_results.configure(
            yscrollcommand=self.benchmark_results_scroll.set)
        self.benchmark_results.tag_configure(
            "recommended", background="#d9f2e3", foreground="#14532d")
        self.benchmark_results.tag_configure(
            "failure", background="#fde8e8", foreground="#9b1c1c")
        self.benchmark_results.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.benchmark_results_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.apply_button = ttk.Button(
            perf, text="Aplicar recomendação", command=self._apply_recommendation,
            state="disabled",
        )
        self.apply_button.pack(anchor="w", pady=(6, 0))

        close_button.pack(anchor="e", padx=14, pady=(0, 10))
        self.bind("<MouseWheel>", lambda e: canvas.yview_scroll(-int(e.delta / 120), "units")
                  if e.widget is not self.benchmark_results and sy.winfo_manager() else None)
        # Restaura o último benchmark persistido da categoria antes de
        # adotar jobs/benchmark em andamento (o dreno sobrescreve as
        # mensagens de progresso, mas a tabela começa preenchida).
        self._render_benchmark_history()
        self._sync_jobs()
        self.refresh()
        self.update_idletasks()
        self._start_ui_drain()
        self._start_manifest_refresh()

    def _add_thread_control(self, header, model_id):
        button = ttk.Button(header, command=lambda: self._show_threads(model_id))
        self._thread_buttons[model_id] = button
        button.pack(side=tk.RIGHT)
        self._refresh_thread_buttons()

    def _refresh_thread_buttons(self):
        for model_id, button in self._thread_buttons.items():
            button.configure(text=f"Threads: {self._read_threads(model_id)}")

    def _show_threads(self, model_id):
        if self._threads_popup is not None:
            same_model = self._threads_popup.model_id == model_id
            self._threads_popup.destroy()
            if same_model:
                return
        anchor = self._thread_buttons[model_id]
        popup = tk.Toplevel(self)
        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(self)
        popup.model_id = model_id
        self._threads_popup = popup
        panel = ttk.Frame(popup, padding=8, relief="solid", borderwidth=1,
                          style="Settings.Inner.TFrame")
        panel.pack(fill=tk.BOTH, expand=True)
        maximum = max_local_asr_threads()
        label = ttk.Label(panel, style="Settings.TLabel")
        label.pack(anchor="w")
        row = ttk.Frame(panel, style="Settings.Inner.TFrame")
        row.pack(fill=tk.X)

        def show_value():
            value = slider.get()
            label.configure(text=f"Threads: {value} (1–{maximum})")
            minus.state(["disabled" if value == 1 else "!disabled"])
            plus.state(["disabled" if value == maximum else "!disabled"])

        def select(value):
            try:
                self._save_threads(model_id, int(value))
            except OSError as error:
                slider.set(self._read_threads(model_id))
                messagebox.showerror("Threads", str(error), parent=popup)
            self._refresh_thread_buttons()
            show_value()

        def step(delta):
            slider.set(slider.get() + delta)
            select(slider.get())

        minus = ttk.Button(row, text="−", width=3, command=lambda: step(-1))
        minus.pack(side=tk.LEFT)
        slider = NodeSlider(row, range(1, maximum + 1), command=select,
                            takefocus=True, background=self.cget("background"))
        slider.pack(side=tk.LEFT, fill=tk.X, expand=True)
        plus = ttk.Button(row, text="+", width=3, command=lambda: step(1))
        plus.pack(side=tk.RIGHT)
        slider.set(self._read_threads(model_id))
        show_value()

        def on_destroy(event):
            if event.widget is popup and self._threads_popup is popup:
                self._threads_popup = None

        popup.bind("<Destroy>", on_destroy)
        popup.bind("<Escape>", lambda _event: popup.destroy())
        popup.bind("<FocusOut>", lambda _event: popup.after_idle(check_focus))

        def check_focus():
            if popup.winfo_exists() and not str(popup.focus_get()).startswith(f"{popup}."):
                popup.destroy()

        popup.update_idletasks()
        x = max(0, anchor.winfo_rootx() + anchor.winfo_width() - popup.winfo_reqwidth())
        y = anchor.winfo_rooty() + anchor.winfo_height()
        if y + popup.winfo_reqheight() > self.winfo_screenheight():
            y = anchor.winfo_rooty() - popup.winfo_reqheight()
        popup.geometry(f"+{x}+{max(0, y)}")
        popup.deiconify()
        slider.focus_set()

    def _build_card(self, parent, model_id):
        entry = LOCAL_ASR_CATALOG[model_id]
        card = ttk.LabelFrame(
            parent, text="", padding=(10, 8),
            style="Settings.TLabelframe",
        )
        card.pack(fill=tk.X, pady=(0, 8))
        # Cabeçalho como no Android: título à esquerda e o controle de
        # threads (fornecido pelo SigApp) à direita, dentro do cartão.
        header = ttk.Frame(card, style="Settings.Inner.TFrame")
        header.pack(fill=tk.X)
        ttk.Label(
            header, text=entry["display_name"], style="LocalAsrTitle.TLabel",
        ).pack(side=tk.LEFT)
        self._add_thread_control(header, model_id)
        if entry.get("description"):
            ttk.Label(
                card, text=entry["description"], style="LocalAsrMuted.TLabel",
                wraplength=440, justify="left",
            ).pack(anchor="w", pady=(4, 0))
        else:
            ttk.Label(
                card, text=f"Prós: {entry['pros']}", style="Settings.TLabel",
                wraplength=440, justify="left",
            ).pack(anchor="w", pady=(4, 0))

        # Sem linha de status no cartão (espaço liberado): o estado aparece
        # só nos botões e na barra de progresso durante o download. A var
        # continua registrada para os testes de estado.
        badge_var = tk.StringVar(master=self, value="")
        ttk.Label(
            card,
            text=(
                f"Em disco: {_fmt_mb_int(float(entry.get('total_bytes', 0)) / 1_000_000)} MB, "
                f"RAM: {_fmt_mb_int(float(entry['ram_gb']) * 1000)} MB"
            ),
            style="LocalAsrMeta.TLabel",
        ).pack(anchor="w", pady=(4, 0))
        progress_var = tk.DoubleVar(master=self, value=0.0)
        progress = ttk.Progressbar(
            card, variable=progress_var, maximum=100.0, length=420
        )
        progress_label = tk.StringVar(master=self, value="")
        # O rótulo do progresso só é empacotado durante o download (nada de
        # linha vazia ocupando espaço abaixo do disco/RAM).
        progress_label_widget = ttk.Label(
            card, textvariable=progress_label, style="LocalAsrMuted.TLabel",
            wraplength=440, justify="left",
        )

        # Como no Android: UM botão de ação à esquerda (Baixar/Cancelar
        # download/Retomar/Instalar) e Excluir à direita.
        buttons = ttk.Frame(card, style="Settings.Inner.TFrame")
        buttons.pack(fill=tk.X, pady=(6, 0))
        buttons.columnconfigure(1, weight=1)
        download_btn = ttk.Button(
            buttons, text="Baixar",
            command=lambda mid=model_id: self._toggle_download(mid),
        )
        delete_btn = ttk.Button(
            buttons, text="Excluir",
            command=lambda mid=model_id: self._confirm_delete(mid),
        )
        download_btn.grid(row=0, column=0, sticky="w")
        delete_btn.grid(row=0, column=1, sticky="e")
        self.cards[model_id] = {
            "frame": card,
            "badge_var": badge_var,
            "progress": progress,
            "progress_var": progress_var,
            "progress_label": progress_label,
            "progress_label_widget": progress_label_widget,
            "download": download_btn,
            "delete": delete_btn,
        }

    def _post_ui(self, fn):
        """Enfileira ``fn`` para a UI thread. Seguro em qualquer thread.

        Não faz nenhuma chamada Tk: apenas ``queue.put`` (thread-safe).
        O dreno (:meth:`_drain_ui_queue`), agendado somente na UI thread,
        executa cada ``fn`` já na UI. Se o modal foi destruído, o dreno
        descarta sem executar.
        """
        if self._destroyed:
            return
        self._ui_queue.put(fn)

    def _start_manifest_refresh(self):
        """Atualiza o manifesto em worker e repinta os cartões pela fila UI."""
        def worker():
            try:
                refresh_manifest_cache_if_stale(root_dir=self.root_dir)
            except Exception:
                pass
            self._post_ui(lambda: self.refresh())

        try:
            threading.Thread(
                target=worker, daemon=True,
                name="asr-manifest-refresh").start()
        except Exception:
            pass

    def _start_worker(self, worker, on_failure, *, name=None):
        """Inicia ``worker``; se o start falhar, roda ``on_failure`` na UI.

        Sem isto, uma falha de ``Thread.start()`` deixava o registro global
        do job/benchmark preso (o ``finally`` que libera fica dentro do
        worker que nunca rodou) e o botão travava no estado anterior.
        """
        try:
            threading.Thread(target=worker, daemon=True, name=name).start()
        except Exception as exc:  # noqa: BLE001 — cleanup é obrigatório
            on_failure(str(exc))
            return False
        return True

    def _start_ui_drain(self):
        """Agenda o dreno periódico. Chamar somente na UI thread."""
        if self._destroyed:
            return
        try:
            self._ui_timer = self.after(_UI_DRAIN_MS, self._drain_ui_queue)
        except tk.TclError:
            self._ui_timer = None

    def _drain_ui_queue(self):
        """Executa na UI thread os callbacks enfileirados pelos workers.

        A exceção de um callback propaga (handler do Tk), mas o próximo
        dreno é sempre reagendado no ``finally``: uma falha não pode matar
        as atualizações de todos os jobs/benchmarks seguintes.
        """
        self._ui_timer = None
        try:
            if self._destroyed:
                return
            try:
                if not self.winfo_exists():
                    return
            except tk.TclError:
                return
            while True:
                try:
                    fn = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                if self._destroyed:
                    continue
                try:
                    if not self.winfo_exists():
                        continue
                except tk.TclError:
                    continue
                try:
                    fn()
                except tk.TclError:
                    # Corrida de fechamento: só engole se o diálogo sumiu;
                    # qualquer outro TclError propaga para o handler do Tk.
                    try:
                        sumiu = self._destroyed or not self.winfo_exists()
                    except tk.TclError:
                        sumiu = True
                    if not sumiu:
                        raise
        finally:
            if not self._destroyed:
                try:
                    if self.winfo_exists():
                        self._ui_timer = self.after(
                            _UI_DRAIN_MS, self._drain_ui_queue)
                except tk.TclError:
                    self._ui_timer = None
        if self._destroyed:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        mudaram_jobs = self._sync_jobs()
        self._sync_benchmark()
        self._sync_benchmark_progress()
        self._maybe_finish_adopted_benchmark()
        if mudaram_jobs:
            self.refresh()
        else:
            self._sync_benchmark_button()

    def _sync_benchmark_button(self):
        """Estado do botão de benchmark conforme o registro global atual.

        Chamado pelo refresh e pelo dreno periódico: quando um benchmark de
        outra categoria termina, o botão volta a ficar disponível sozinho.
        """
        bloqueia = any(
            job.get("kind") in ("install", "delete")
            for job in self._jobs.values()
        )
        try:
            if self._benchmark_running:
                if self._benchmark_cancel.is_set():
                    self.benchmark_button.configure(
                        text="Cancelando teste...", state="disabled")
                else:
                    self.benchmark_button.configure(
                        text="Cancelar teste", state="normal")
            elif _active_benchmark(self._bench_key) is not None:
                self.benchmark_button.configure(
                    text="Benchmark", state="disabled")
            else:
                self.benchmark_button.configure(
                    text="Benchmark",
                    state="disabled" if bloqueia else "normal")
        except tk.TclError:
            pass

    def _sync_benchmark(self):
        """Adota benchmark global ativo da MESMA categoria nesta raiz."""
        if self._benchmark_running:
            return
        info = _active_benchmark(self._bench_key)
        if info is None:
            return
        done = info.get("done")
        if done is not None and done.is_set():
            return
        if info.get("category") != self.category:
            try:
                self.benchmark_var.set(
                    "Outro teste de desempenho (outra categoria) está em "
                    "andamento; aguarde terminar.")
                self.apply_button.configure(state="disabled")
            except tk.TclError:
                pass
            return
        info.setdefault("started_at", time.monotonic())
        info.setdefault("progress", {})
        info.setdefault("modelos", [])
        info.setdefault("pontos", [])
        info.setdefault("total", 0)
        adocao_nova = self._benchmark_info is not info
        self._benchmark_info = info
        self._benchmark_running = True
        self._benchmark_cancel = info.get("cancel") or self._benchmark_cancel
        if adocao_nova:
            # Benchmark de verdade em andamento: a tabela do histórico é
            # substituída quando ele terminar (o progresso assume a seção).
            self._clear_benchmark_table()
        try:
            if self._benchmark_cancel.is_set():
                self.benchmark_button.configure(
                    text="Cancelando teste...", state="disabled")
            else:
                self.benchmark_button.configure(text="Cancelar teste")
            self.apply_button.configure(state="disabled")
            self.benchmark_var.set("Teste de desempenho em andamento...")
        except tk.TclError:
            pass
        self._sync_benchmark_progress()

    def _request_benchmark_cancel(self):
        """Pede cancelamento e mostra o estado enquanto o worker encerra."""
        if not self._benchmark_running:
            return
        try:
            self._benchmark_cancel.set()
        except Exception:
            pass
        try:
            self.benchmark_button.configure(
                text="Cancelando teste...", state="disabled")
        except tk.TclError:
            pass
        self._sync_benchmark_progress()

    def _maybe_finish_adopted_benchmark(self):
        """Na UI thread: conclui benchmark adotado cujo worker terminou."""
        info = self._benchmark_info
        if not self._benchmark_running or info is None:
            return
        if info.get("category") != self.category:
            return
        done = info.get("done")
        if done is None or not done.is_set():
            return
        if _active_benchmark(self._bench_key) is info:
            return
        self._finish_benchmark(info)

    def _prepare_benchmark_bars(self, modelos=None):
        """Cria uma barra por modelo instalado, na ordem em que será testado."""
        for filho in self.benchmark_models_frame.winfo_children():
            filho.destroy()
        self._bench_bar_rows.clear()
        if modelos is not None:
            # A ordem das barras é a ordem do teste (payload do engine), não
            # uma releitura do disco: preserva exatamente a sequência recebida.
            permitidos = set(self.model_ids)
            ordem = [m for m in modelos if m in permitidos]
        else:
            try:
                instalados = set(installed_model_ids(self.root_dir))
            except Exception:
                instalados = set()
            ordem = [m for m in self.model_ids if m in instalados]
        for model_id in ordem:
            linha = ttk.Frame(
                self.benchmark_models_frame, style="Settings.Inner.TFrame"
            )
            linha.pack(fill=tk.X, pady=(2, 0))
            ttk.Label(
                linha,
                text=LOCAL_ASR_CATALOG[model_id]["display_name"],
                style="Settings.TLabel",
                width=16,
            ).pack(side=tk.LEFT)
            valor = tk.DoubleVar(master=self, value=0.0)
            ttk.Progressbar(
                linha, variable=valor, maximum=100.0, length=130
            ).pack(side=tk.LEFT, padx=(4, 6))
            rotulo = tk.StringVar(master=self, value="Aguardando")
            ttk.Label(
                linha, textvariable=rotulo, style="LocalAsrMuted.TLabel", width=20
            ).pack(side=tk.LEFT)
            self._bench_bar_rows[model_id] = (valor, rotulo)

    def _benchmark_status_text(self, info, total, progresso):
        def _inteiro(valor):
            try:
                return int(valor or 0)
            except (TypeError, ValueError):
                return 0

        started = info.get("started_at")
        if info.get("elapsed_seconds") is not None:
            elapsed = float(info.get("elapsed_seconds") or 0)
        elif started is not None:
            elapsed = max(0.0, time.monotonic() - float(started))
        else:
            elapsed = 0.0
        modelos = list(info.get("modelos") or [])
        pontos = list(info.get("pontos") or [])
        planned = _inteiro(info.get("planned_total"))
        if not planned and modelos and pontos:
            planned = len(modelos) * len(pontos)
        elif not planned and modelos and total:
            planned = len(modelos) * total
        if modelos:
            completed = sum(_inteiro(progresso.get(m)) for m in modelos)
        else:
            completed = sum(_inteiro(v) for v in progresso.values())
        cancel = info.get("cancel")
        prefixo = ("Cancelando teste… · " if cancel is not None
                   and cancel.is_set() else "")
        partes = [f"Decorrido {_fmt_elapsed(elapsed)}"]
        if planned and completed >= planned:
            partes.append("concluído")
        elif planned and completed > 0:
            restante = elapsed / completed * (planned - completed)
            partes.append(f"restante estimado {_fmt_elapsed(restante)}")
        elif planned:
            partes.append("estimando restante")
        else:
            partes.append("preparando")
        modelo_atual = info.get("current_model_id")
        if modelo_atual in LOCAL_ASR_CATALOG:
            detalhe = LOCAL_ASR_CATALOG[modelo_atual]["display_name"]
            threads = _inteiro(info.get("current_threads"))
            if threads > 0:
                detalhe += f" — {threads} threads"
            if planned and modelos:
                detalhe += f" ({completed}/{planned})"
            partes.append(detalhe)
        return prefixo + " · ".join(partes)

    def _sync_benchmark_progress(self):
        info = self._benchmark_info
        if info is None:
            return
        if not self._bench_bar_rows and info.get("modelos"):
            self._prepare_benchmark_bars(info.get("modelos"))
        try:
            total = int(info.get("total") or 0)
        except (TypeError, ValueError):
            total = 0
        progresso = info.get("progress") or {}
        modelo_atual = info.get("current_model_id")
        threads_atual = info.get("current_threads")
        for model_id, linha in list(self._bench_bar_rows.items()):
            try:
                done = int(progresso.get(model_id) or 0)
            except (TypeError, ValueError):
                done = 0
            try:
                if total:
                    # Trunca (não arredonda): 1/6 = 16%, 2/6 = 33%...
                    pct = max(0, min(100, int(100.0 * done / total)))
                    texto = f"{pct}% ({done}/{total})"
                    if model_id == modelo_atual and threads_atual:
                        texto += f" · {int(threads_atual)} threads"
                else:
                    pct = 0
                    texto = "Aguardando"
                linha[0].set(pct)
                linha[1].set(texto)
            except (tk.TclError, TypeError, ValueError):
                pass
        try:
            self.benchmark_status_var.set(
                self._benchmark_status_text(info, total, progresso))
        except tk.TclError:
            pass
        cancel = info.get("cancel")
        if cancel is not None and cancel.is_set() and self._benchmark_running:
            try:
                self.benchmark_button.configure(
                    text="Cancelando teste...", state="disabled")
            except tk.TclError:
                pass

    def _clear_benchmark_table(self):
        self.recommendation = {}
        self._recommendation_valid = False
        self._benchmark_valid_results = []
        self._benchmark_failures = []
        self._clear_recommendation_frame()
        tree = getattr(self, "benchmark_results", None)
        if tree is not None:
            try:
                for iid in tree.get_children():
                    tree.delete(iid)
            except tk.TclError:
                pass
        try:
            self.apply_button.configure(state="disabled")
        except Exception:
            pass

    def _clear_recommendation_frame(self):
        frame = getattr(self, "benchmark_recommendation_frame", None)
        if frame is None:
            return
        for filho in frame.winfo_children():
            try:
                filho.destroy()
            except tk.TclError:
                pass

    def _fill_recommendation_frame(self, aplicaveis):
        """Grade nome | -> | valor: coluna do valor sempre na mesma posição."""
        self._clear_recommendation_frame()
        frame = self.benchmark_recommendation_frame
        ttk.Label(frame, text="Recomendação:", style="LocalAsrMuted.TLabel",
                  ).grid(row=0, column=0, sticky="w")
        servidor_para_modelo = {
            servidor: modelo
            for modelo, servidor in LOCAL_ASR_SERVER_BY_MODEL_ID.items()}
        for linha, (servidor, threads) in enumerate(aplicaveis, 1):
            modelo_id = servidor_para_modelo.get(servidor)
            nome = (LOCAL_ASR_CATALOG.get(modelo_id, {})
                    .get("display_name") or modelo_id or servidor)
            ttk.Label(frame, text=nome, style="LocalAsrMuted.TLabel",
                      ).grid(row=linha, column=0, sticky="w", padx=(0, 6))
            ttk.Label(frame, text="->", style="LocalAsrMuted.TLabel",
                      ).grid(row=linha, column=1, sticky="w", padx=(0, 6))
            ttk.Label(frame, text=f"{threads} threads",
                      style="LocalAsrMuted.TLabel",
                      ).grid(row=linha, column=2, sticky="w")

    def _load_history_record(self):
        """Último benchmark persistido desta categoria (None se inválido).

        A tabela do histórico é sempre restaurada: a quantidade de núcleos
        e a RAM no momento da medição entram no registro, e a recomendação
        de hardware diferente é exibida com "Aplicar" desabilitado.
        """
        try:
            estado = load_benchmark_history(self.root_dir)
        except Exception:
            return None
        registro = (estado.get("categories") or {}).get(self.category)
        if not isinstance(registro, dict):
            return None
        return registro

    def _render_benchmark_history(self):
        """Pinta a tabela com o último benchmark persistido da categoria."""
        registro = self._load_history_record()
        if registro is None:
            self._clear_benchmark_table()
            return None
        try:
            self._benchmark_elapsed_seconds = (
                float(registro.get("elapsed_seconds") or 0.0))
        except (TypeError, ValueError):
            self._benchmark_elapsed_seconds = None
        self._benchmark_from_history = True
        self._render_benchmark_result(registro, None)
        return registro

    def _show_interrupted_benchmark(self, mensagem, elapsed, rotulo):
        """Falha/cancelamento não apagam a tabela: reapresenta o histórico.

        Com registro persistido, a tabela volta a mostrar o último benchmark
        concluído (o novo teste não produziu resultados); sem registro, a
        tabela atual fica como está.
        """
        registro = self._load_history_record()
        if registro is not None:
            try:
                self._benchmark_elapsed_seconds = (
                    float(registro.get("elapsed_seconds") or 0.0))
            except (TypeError, ValueError):
                self._benchmark_elapsed_seconds = None
            self._benchmark_from_history = True
            self._render_benchmark_result(registro, None)
        try:
            self.benchmark_var.set(mensagem)
            if elapsed is not None:
                self.benchmark_status_var.set(
                    f"Decorrido {_fmt_elapsed(elapsed)} · {rotulo}")
        except tk.TclError:
            pass

    def _sync_jobs(self):
        """Adota jobs globais ativos e limpa locais já finalizados.

        Retorna True se a tela precisa repintar (job adotado novo ou job
        concluído removido) — é o que permite ao job adotado de um diálogo
        anterior limpar sozinho quando o worker termina.
        """
        mudaram = False
        with _ACTIVE_JOBS_LOCK:
            snapshot = dict(_ACTIVE_MODEL_JOBS)
        for mid in getattr(self, "model_ids", ()):
            job = snapshot.get(mid)
            if job is not None and self._jobs.get(mid) is not job:
                self._jobs[mid] = job
                mudaram = True
        for mid in list(self._jobs):
            local = self._jobs[mid]
            done = local.get("done")
            if done is not None and done.is_set():
                with _ACTIVE_JOBS_LOCK:
                    atual = _ACTIVE_MODEL_JOBS.get(mid)
                if atual is not local:
                    self._jobs.pop(mid, None)
                    mudaram = True
        return mudaram

    def refresh(self):
        self._sync_jobs()
        self._sync_benchmark()

        def visivel(widget, mostrar):
            # grid_remove preserva as opções; grid() as reaplica ao
            # reexibir — a visibilidade volta de verdade após um job.
            if mostrar:
                widget.grid()
            else:
                widget.grid_remove()

        for model_id, widgets in self.cards.items():
            try:
                status = get_model_status(model_id, self.root_dir)
            except Exception:
                status = {"state": "not_downloaded", "partial_bytes": 0}
            state = status["state"]
            job = self._jobs.get(model_id)
            if job is not None:
                kind = job.get("kind", "download")
                if kind == "download":
                    widgets["badge_var"].set(STATUS_LABELS["downloading"])
                    visivel(widgets["download"], True)
                    # Como no Android, Excluir continua visível/habilitado
                    # durante o download: _confirm_delete pausa e exclui.
                    visivel(widgets["delete"], True)
                    widgets["download"].configure(
                        state="normal", text="Pausar",
                        command=lambda mid=model_id: self._toggle_download(
                            mid),
                    )
                    widgets["delete"].configure(state="normal", text="Excluir")
                else:
                    rotulo = STATUS_LABELS.get(
                        "installing" if kind == "install" else "deleting",
                        kind)
                    widgets["badge_var"].set(rotulo)
                    visivel(widgets["download"], True)
                    visivel(widgets["delete"], False)
                    widgets["download"].configure(
                        state="disabled", text=rotulo)
                    widgets["delete"].configure(
                        state="disabled", text="Excluir")
                continue
            widgets["progress"].pack_forget()
            widgets["progress_label"].set("")
            widgets["progress_label_widget"].pack_forget()
            if state == "installed":
                widgets["badge_var"].set(STATUS_LABELS["installed"])
                # Instalado: a ação some e só Excluir permanece.
                visivel(widgets["download"], False)
                visivel(widgets["delete"], True)
                widgets["download"].configure(
                    state="disabled", text="Instalado",
                    command=lambda mid=model_id: self._toggle_download(mid),
                )
                widgets["delete"].configure(state="normal", text="Excluir")
            elif state == "downloaded":
                widgets["badge_var"].set(STATUS_LABELS["downloaded"])
                # Baixado: o próprio botão de ação vira Instalar.
                visivel(widgets["download"], True)
                visivel(widgets["delete"], True)
                widgets["download"].configure(
                    state="normal", text="Instalar",
                    command=lambda mid=model_id: self._start_install(mid),
                )
                widgets["delete"].configure(state="normal", text="Excluir")
            else:
                parcial = int(status.get("partial_bytes") or 0)
                if parcial:
                    faltam = max(
                        int(status.get("total_bytes") or 0) - parcial, 0)
                    widgets["badge_var"].set(
                        f"Pausado — falta {_fmt_size(faltam)}"
                        if faltam else "Pausado")
                else:
                    widgets["badge_var"].set(STATUS_LABELS.get(state, state))
                # Parcial = download pausado: Retomar (o arquivo .part é
                # preservado; nenhum dado é descartado).
                visivel(widgets["download"], True)
                visivel(widgets["delete"], bool(parcial))
                widgets["download"].configure(
                    state="normal",
                    text="Retomar" if parcial else "Baixar",
                    command=lambda mid=model_id: self._toggle_download(mid),
                )
                widgets["delete"].configure(
                    state="normal" if parcial else "disabled",
                    text="Excluir")
        self._sync_benchmark_button()

    def _set_progress(self, model_id, done, total, filename):
        def aplicar():
            if self._destroyed or model_id not in self.cards:
                return
            widgets = self.cards[model_id]
            pct = (100.0 * done / total) if total else 0.0
            widgets["progress_var"].set(max(0.0, min(100.0, pct)))
            widgets["progress"].pack(anchor="w", pady=(2, 0))
            widgets["progress_label_widget"].pack(anchor="w")
            widgets["progress_label"].set(
                f"{_fmt_mb(done)} / {_fmt_mb(total)} MB "
                f"({pct:.0f}%) — {filename}"
            )
        self._post_ui(aplicar)

    def _toggle_download(self, model_id):
        self._sync_jobs()
        job = self._jobs.get(model_id)
        if job is not None:
            try:
                job["cancel"].set()
            except Exception:
                pass
            return
        if _active_job(model_id) is not None:
            self._sync_jobs()
            self.refresh()
            return
        cancel = threading.Event()
        done = threading.Event()
        job = {"kind": "download", "cancel": cancel, "done": done}
        if not _claim_job(model_id, job):
            self._sync_jobs()
            self.refresh()
            return
        self._jobs[model_id] = job
        try:
            self.refresh()
        except Exception:
            pass

        def worker():
            erro = None
            try:
                download_model(
                    model_id,
                    root_dir=self.root_dir,
                    cancel_event=cancel,
                    progress_cb=lambda done_, total, nome: self._set_progress(
                        model_id, done_, total, nome
                    ),
                )
            except Exception as exc:  # noqa: BLE001 — UI mostra a mensagem
                if not cancel.is_set():
                    erro = str(exc)
            with _ACTIVE_JOBS_LOCK:
                pendente = job.get("delete_pending")
            if not pendente:
                _release_job(model_id, job)
                done.set()
                self._post_ui(
                    lambda _m=model_id, _e=erro: self._download_done(_m, _e))
                return
            # Excluir durante o download: o MESMO worker executa a exclusão
            # com o registro global RETIDO até o fim (sem janela para um
            # Retomar/Benchmark alheio entre a pausa e a exclusão).
            erro_delete = None
            resultado_delete = None
            try:
                resultado_delete = delete_model_files(
                    model_id, root_dir=self.root_dir)
            except Exception as exc:  # noqa: BLE001
                erro_delete = str(exc)
            finally:
                _release_job(model_id, job)
                done.set()
            self._post_ui(
                lambda _m=model_id, _e=erro_delete,
                _r=resultado_delete: self._delete_done(_m, _e, _r))

        def _falha_start(erro):
            _release_job(model_id, job)
            done.set()
            self._download_done(model_id, erro)

        self._start_worker(worker, _falha_start)

    def _download_done(self, model_id, erro):
        if self._destroyed:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        job = self._jobs.pop(model_id, None)
        if job is not None:
            with _ACTIVE_JOBS_LOCK:
                pendente = job.get("delete_pending")
            if pendente:
                # O worker terminou antes de ver o flag: a exclusão
                # confirmada ainda acontece (novo job de delete, registro
                # livre). Enfileira pela fila UI como todo encadeamento
                # pós-worker.
                self.refresh()
                self._post_ui(
                    lambda _m=model_id: self._iniciar_delete(_m))
                return
        try:
            self.refresh()
        except tk.TclError:
            return
        if erro:
            try:
                messagebox.showerror(
                    "Modelos locais",
                    f"Falha no download de {model_id}:\n{erro}",
                    parent=self,
                )
            except tk.TclError:
                pass
            return
        try:
            self.on_models_changed()
        except tk.TclError:
            pass

    def _start_install(self, model_id):
        self._sync_jobs()
        self._sync_benchmark()
        if (self._benchmark_running
                or _active_benchmark(self._bench_key) is not None):
            return
        if model_id in self._jobs or _active_job(model_id) is not None:
            self.refresh()
            return
        job = {"kind": "install", "cancel": threading.Event(),
               "done": threading.Event()}
        if not _claim_job(model_id, job):
            self._sync_jobs()
            self.refresh()
            return
        self._jobs[model_id] = job
        done = job["done"]
        self.refresh()

        def worker():
            erro = None
            try:
                def _validate(mid, target):
                    # Import tardio: o validador vive no engine e é
                    # implementado por outra frente (seção 2.5).
                    from local_asr_engine import (
                        validate_installed_model_runtime,
                    )
                    return validate_installed_model_runtime(
                        mid, target, root_dir=self.root_dir)

                install_model(model_id, root_dir=self.root_dir,
                              validate_runtime_cb=_validate)
            except Exception as exc:  # noqa: BLE001
                erro = str(exc)
            finally:
                _release_job(model_id, job)
                done.set()
            self._post_ui(
                lambda _m=model_id, _e=erro: self._install_done(_m, _e))

        def _falha_start(erro):
            _release_job(model_id, job)
            done.set()
            self._install_done(model_id, erro)

        self._start_worker(worker, _falha_start)

    def _install_done(self, model_id, erro):
        if self._destroyed:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._jobs.pop(model_id, None)
        try:
            self.refresh()
        except tk.TclError:
            return
        if erro:
            try:
                messagebox.showerror(
                    "Modelos locais",
                    f"Falha ao instalar {model_id}:\n{erro}",
                    parent=self,
                )
            except tk.TclError:
                pass
            return
        try:
            self.on_models_changed()
        except tk.TclError:
            pass

    def _confirm_delete(self, model_id):
        self._sync_jobs()
        self._sync_benchmark()
        if (self._benchmark_running
                or _active_benchmark(self._bench_key) is not None):
            return
        entry = LOCAL_ASR_CATALOG[model_id]
        aviso_runtime = ""
        if entry.get("requires_runtime"):
            aviso_runtime = (
                "\n\nSe este for o último modelo que usa o runtime Sherpa-ONNX, "
                "as DLLs compartilhadas também serão removidas."
            )
        job = self._jobs.get(model_id)
        pergunta = f"Excluir os arquivos de {entry['display_name']}?"
        if job is not None:
            # Download em curso: Excluir pausa o download (o .part é
            # preservado) e exclui quando o worker terminar. A troca de
            # kind é atômica: o mesmo job vira delete, o worker do
            # download vê o flag e executa a exclusão ao final.
            if job.get("kind", "download") != "download":
                return
            if job.get("delete_pending"):
                # Já confirmado e aguardando a pausa: sem nova pergunta.
                return
            pergunta += " O download em curso será pausado."
        if not messagebox.askyesno(
            "Excluir arquivos",
            f"{pergunta}{aviso_runtime}",
            parent=self,
        ):
            return
        if job is not None:
            with _ACTIVE_JOBS_LOCK:
                if job.get("delete_pending"):
                    return
                # Escrita atômica sob o mesmo lock que o worker usa para
                # ler: o worker ou vê o download normal, ou vê o delete.
                # O kind vira delete na hora: o benchmark não inicia
                # enquanto a exclusão confirmada está pendente e o
                # fechamento cancela/exclui de forma coerente.
                job["delete_pending"] = True
                job["kind"] = "delete"
            try:
                job["cancel"].set()
            except Exception:
                pass
            return
        # Sem job: encadeia o início pela fila UI (mesma disciplina de
        # todo encadeamento pós-decisão do painel).
        self._post_ui(
            lambda _m=model_id, _e=entry: self._iniciar_delete(_m, _e))

    def _iniciar_delete(self, model_id, entry=None):
        self._sync_jobs()
        self._sync_benchmark()
        if (self._benchmark_running
                or _active_benchmark(self._bench_key) is not None):
            return
        if model_id in self._jobs or _active_job(model_id) is not None:
            self.refresh()
            return
        if entry is None:
            entry = LOCAL_ASR_CATALOG[model_id]
        job = {"kind": "delete", "cancel": threading.Event(),
               "done": threading.Event()}
        if not _claim_job(model_id, job):
            self._sync_jobs()
            self.refresh()
            return
        self._jobs[model_id] = job
        done = job["done"]
        self.refresh()

        def worker():
            erro = None
            resultado = None
            try:
                resultado = delete_model_files(
                    model_id, root_dir=self.root_dir)
            except Exception as exc:  # noqa: BLE001
                erro = str(exc)
            finally:
                _release_job(model_id, job)
                done.set()
            self._post_ui(
                lambda _m=model_id, _e=erro, _r=resultado:
                self._delete_done(_m, _e, _r))

        def _falha_start(erro):
            _release_job(model_id, job)
            done.set()
            self._delete_done(model_id, erro)

        self._start_worker(worker, _falha_start)

    def _delete_done(self, model_id, erro, resultado=None):
        if self._destroyed:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._jobs.pop(model_id, None)
        try:
            self.refresh()
        except tk.TclError:
            return
        if erro:
            try:
                messagebox.showerror(
                    "Modelos locais",
                    f"Falha ao excluir {model_id}:\n{erro}",
                    parent=self,
                )
            except tk.TclError:
                pass
            return
        if isinstance(resultado, dict) and resultado.get(
                "runtime_pending_restart"):
            try:
                messagebox.showinfo(
                    "Modelos locais",
                    "Arquivos do modelo excluídos. As DLLs compartilhadas "
                    "do Sherpa-ONNX (em uso nesta sessão) serão removidas "
                    "automaticamente na próxima abertura do SIG.",
                    parent=self,
                )
            except tk.TclError:
                pass
        try:
            self.on_models_changed()
        except tk.TclError:
            pass

    def _start_benchmark(self):
        self._sync_jobs()
        self._sync_benchmark()
        if any(job.get("kind") in ("install", "delete")
               for job in self._jobs.values()):
            return
        if self._benchmark_running:
            # Próprio ou adotado da mesma categoria: cancela o evento comum.
            self._request_benchmark_cancel()
            return
        ativo = _active_benchmark(self._bench_key)
        if ativo is not None:
            if ativo.get("category") == self.category:
                self._sync_benchmark()
            else:
                self.benchmark_var.set(
                    "Outro teste de desempenho (outra categoria) está em "
                    "andamento; aguarde terminar.")
            self.refresh()
            return
        cancel = threading.Event()
        done = threading.Event()
        info = {"category": self.category,
                "cancel": cancel, "done": done,
                "resultado": None, "erro": None,
                "modelos": None, "progress": {}, "total": 0,
                "pontos": [], "planned_total": 0,
                "current_model_id": None, "current_threads": None,
                "started_at": time.monotonic(), "elapsed_seconds": None}
        if not _benchmark_claim(self._bench_key, info):
            self._sync_benchmark()
            self.refresh()
            return
        # Só o início real de um novo benchmark substitui/limpa a tabela:
        # instalar/excluir modelos e reabrir o modal preservam o histórico.
        self._clear_benchmark_table()
        self._prepare_benchmark_bars()
        self._benchmark_info = info
        self._benchmark_running = True
        self._benchmark_cancel = cancel
        self._benchmark_elapsed_seconds = None
        self.benchmark_button.configure(text="Cancelar teste",
                                        state="normal")
        self.apply_button.configure(state="disabled")
        self.benchmark_var.set("Preparando áudio de benchmark...")
        self.benchmark_status_var.set("Decorrido 00:00 · preparando")

        def progresso(mensagem):
            self._post_ui(
                lambda _msg=mensagem: self._safe_benchmark_msg(_msg))

        def detalhe(payload):
            # Mantém o progresso no registro global para um diálogo reaberto
            # durante o benchmark adotar as barras no mesmo ponto.
            if not isinstance(payload, dict):
                return
            with _ACTIVE_JOBS_LOCK:
                if payload.get("tipo") == "inicio":
                    modelos = list(payload.get("modelos") or [])
                    pontos = list(payload.get("pontos") or [])
                    info["modelos"] = modelos
                    info["pontos"] = pontos
                    info["total"] = len(pontos)
                    info["planned_total"] = len(modelos) * len(pontos)
                    progresso = info.setdefault("progress", {})
                    for model_id in modelos:
                        progresso.setdefault(model_id, 0)
                    if modelos:
                        info["current_model_id"] = modelos[0]
                        info["current_threads"] = (
                            pontos[0] if pontos else None)
                elif payload.get("tipo") == "progresso":
                    try:
                        total = int(payload.get("total")
                                    or info.get("total") or 0)
                    except (TypeError, ValueError):
                        total = 0
                    info["total"] = total
                    model_id = payload.get("model_id")
                    if model_id is not None:
                        try:
                            done = int(payload.get("done") or 0)
                        except (TypeError, ValueError):
                            done = 0
                        info.setdefault("progress", {})[model_id] = done
                        info["current_model_id"] = model_id
                        threads = payload.get("current_threads")
                        if threads is None:
                            pontos = list(info.get("pontos") or [])
                            if pontos and done < len(pontos):
                                threads = pontos[done]
                            elif pontos:
                                threads = pontos[-1]
                        try:
                            info["current_threads"] = (
                                int(threads) if threads else None)
                        except (TypeError, ValueError):
                            info["current_threads"] = None
                        modelos = list(info.get("modelos") or [])
                        pontos = list(info.get("pontos") or [])
                        if modelos and pontos:
                            info["planned_total"] = (
                                len(modelos) * len(pontos))

        def worker():
            erro = None
            resultado = None
            try:
                bench = ensure_benchmark_audio(
                    root_dir=self.root_dir, cancel_event=cancel
                )
                resultado = run_local_asr_benchmark(
                    self.category, bench, root_dir=self.root_dir,
                    cancel_event=cancel,
                    progress_cb=progresso,
                    progress_detail_cb=detalhe,
                )
            except Exception as exc:  # noqa: BLE001
                if not cancel.is_set():
                    erro = str(exc)
            finally:
                info["resultado"] = resultado
                info["erro"] = erro
                info["elapsed_seconds"] = max(
                    0.0, time.monotonic() - float(info["started_at"]))
                # Persistência aqui no worker: sobrevive ao fechamento do
                # modal (o _post_ui abaixo é descartado se a janela morreu).
                # Nada medido (ex.: nenhum modelo instalado) não sobrescreve
                # o histórico anterior.
                if (erro is None and isinstance(resultado, dict)
                        and (resultado.get("results")
                             or resultado.get("failures"))):
                    try:
                        record_benchmark_result(
                            self.category, resultado,
                            hardware=resultado.get("hardware"),
                            elapsed_seconds=info["elapsed_seconds"],
                            root_dir=self.root_dir)
                    except Exception:
                        pass  # histórico é melhor-esforço; a UI mostra o vivo
                _benchmark_release(self._bench_key, info)
                done.set()
            self._post_ui(lambda: self._finish_benchmark(info))

        def _falha_start(erro):
            info["erro"] = erro
            info["elapsed_seconds"] = max(
                0.0, time.monotonic() - float(info["started_at"]))
            _benchmark_release(self._bench_key, info)
            done.set()
            self._finish_benchmark(info)

        self._start_worker(worker, _falha_start)

    def _safe_benchmark_msg(self, mensagem):
        if self._destroyed:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            self.benchmark_var.set(mensagem)
        except tk.TclError:
            pass
        self._sync_benchmark_progress()

    def _finish_benchmark(self, info):
        """Conclui na UI sem duplicar (dono via fila, adotante via dreno)."""
        if self._destroyed:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        if self._benchmark_info is not info:
            return
        if info.get("elapsed_seconds") is not None:
            self._benchmark_elapsed_seconds = float(
                info.get("elapsed_seconds") or 0)
        elif info.get("started_at") is not None:
            self._benchmark_elapsed_seconds = max(
                0.0, time.monotonic() - float(info["started_at"]))
        # Último ponto do engine: sincroniza as barras antes de limpar o info.
        self._sync_benchmark_progress()
        self._benchmark_info = None
        self._render_benchmark_result(info.get("resultado"), info.get("erro"))

    def _valid_result_items(self, results, *, historical=False):
        """Só medições bem-formadas desta categoria entram na tabela."""
        validos = []
        vistos = set()
        for raw in results or []:
            if not isinstance(raw, dict):
                continue
            model_id = raw.get("model_id")
            if not isinstance(model_id, str) or not model_id:
                continue
            entry = LOCAL_ASR_CATALOG.get(model_id)
            if not historical and (entry is None or entry.get("category") != self.category):
                continue
            try:
                threads = int(raw.get("threads"))
                speed = float(raw.get("speed_x") or 0)
                rtf = float(raw.get("rtf") or 0)
                p95 = float(raw.get("chunk_p95_ms") or 0)
                pct = float(raw.get("pct_on_time") or 0)
            except (TypeError, ValueError):
                continue
            if (threads <= 0 or not math.isfinite(speed) or speed <= 0
                    or not math.isfinite(rtf) or rtf < 0
                    or not math.isfinite(p95) or p95 < 0
                    or not math.isfinite(pct) or not 0 <= pct <= 100):
                continue
            chave = (model_id, threads)
            if chave in vistos:
                continue
            vistos.add(chave)
            item = dict(raw)
            item.update({"model_id": model_id, "threads": threads,
                         "speed_x": speed, "rtf": rtf,
                         "chunk_p95_ms": p95, "pct_on_time": pct})
            validos.append(item)
        return validos

    def _valid_failure_items(self, failures, *, historical=False):
        """Normaliza failures do motor: dicts com modelo, threads e erro."""
        validos = []
        vistos = set()
        for raw in failures or []:
            if not isinstance(raw, dict):
                continue
            model_id = raw.get("model_id")
            if not isinstance(model_id, str) or not model_id:
                continue
            entry = LOCAL_ASR_CATALOG.get(model_id)
            if not historical and (entry is None or entry.get("category") != self.category):
                continue
            try:
                threads = int(raw.get("threads"))
            except (TypeError, ValueError):
                continue
            if threads <= 0:
                continue
            erro = str(raw.get("error") or "").strip() or "erro desconhecido"
            chave = (model_id, threads, erro)
            if chave in vistos:
                continue
            vistos.add(chave)
            validos.append({"model_id": model_id, "threads": threads,
                            "error": erro})
        return validos

    def _validated_recommendation(self, recommendation, valid_results):
        """Aceita só recomendação com linha medida, modelo instalado e servidor certo."""
        if not isinstance(recommendation, dict) or not recommendation:
            return {}, "a recomendação não foi retornada"
        model_id = recommendation.get("recommended_model_id")
        server = recommendation.get("recommended_server_name")
        raw_threads = recommendation.get("recommended_threads")
        try:
            threads = int(raw_threads) if raw_threads is not None else None
        except (TypeError, ValueError):
            threads = None
        entry = LOCAL_ASR_CATALOG.get(model_id) if model_id else None
        if (not model_id or entry is None
                or entry.get("category") != self.category
                or threads is None or threads <= 0 or not server):
            return {}, "dados incompletos da recomendação"
        if recommendation.get("needs_install"):
            return {}, "o modelo recomendado ainda precisa ser instalado"
        if (model_id, threads) not in {
                (item.get("model_id"), item.get("threads"))
                for item in valid_results}:
            return {}, ("a recomendação não corresponde a uma medição "
                       "válida concluída")
        try:
            instalados = set(installed_model_ids(self.root_dir) or ())
        except Exception:
            instalados = set()
        if model_id not in instalados:
            return {}, "o modelo recomendado não está instalado"
        expected = LOCAL_ASR_SERVER_BY_MODEL_ID.get(model_id)
        if expected and server != expected:
            return {}, "o servidor recomendado não corresponde ao modelo"
        rec = dict(recommendation)
        rec.update({"recommended_model_id": model_id,
                    "recommended_threads": threads,
                    "recommended_server_name": str(server),
                    "needs_install": False})
        return rec, None

    def _populate_benchmark_results(self, valid_results, failures,
                                    recommendation):
        tree = getattr(self, "benchmark_results", None)
        if tree is None:
            return
        try:
            for iid in tree.get_children():
                tree.delete(iid)
        except tk.TclError:
            return
        # Destaca a linha com a thread IDEAL de CADA modelo medido (não só a
        # do modelo vencedor da recomendação).
        ideais = ideal_threads_by_model(self.category, valid_results)
        for indice, item in enumerate(valid_results):
            model_id = item["model_id"]
            valores = [
                LOCAL_ASR_CATALOG.get(model_id, {}).get("display_name", model_id),
                item["threads"],
                f"{item['speed_x']:.1f}×".replace(".", ","),
                f"{item['rtf']:.3f}".replace(".", ","),
            ]
            if self.category == "streaming":
                valores.extend([
                    f"{item['chunk_p95_ms']:.0f} ms",
                    f"{item['pct_on_time']:.0f}%",
                ])
            tags = (("recommended",)
                    if ideais.get(model_id) == item["threads"] else ())
            try:
                tree.insert("", "end", iid=f"result-{indice}",
                            values=valores, tags=tags)
            except tk.TclError:
                pass
        for indice, item in enumerate(failures):
            model_id = item["model_id"]
            valores = [
                LOCAL_ASR_CATALOG.get(model_id, {}).get("display_name", model_id),
                item["threads"], "falhou", item["error"],
            ]
            if self.category == "streaming":
                valores.extend(["", ""])
            try:
                tree.insert("", "end", iid=f"failure-{indice}",
                            values=valores, tags=("failure",))
            except tk.TclError:
                pass

    def _render_benchmark_result(self, resultado, erro):
        do_historico = bool(getattr(self, "_benchmark_from_history", False))
        self._benchmark_from_history = False
        self._benchmark_running = False
        elapsed = getattr(self, "_benchmark_elapsed_seconds", None)
        try:
            self.benchmark_button.configure(
                text="Benchmark", state="normal")
            self.apply_button.configure(state="disabled")
        except tk.TclError:
            return
        if erro:
            self._show_interrupted_benchmark(
                f"Falha no benchmark: {erro}", elapsed, "falhou")
            return
        if not resultado:
            self._show_interrupted_benchmark(
                "Benchmark cancelado.", elapsed, "cancelado")
            return

        valid_results = self._valid_result_items(
            resultado.get("results"), historical=do_historico)
        failures = self._valid_failure_items(
            resultado.get("failures"), historical=do_historico)
        self._benchmark_valid_results = valid_results
        self._benchmark_failures = failures
        raw_rec = resultado.get("recommendation")
        rec, invalid_reason = self._validated_recommendation(
            raw_rec, valid_results)
        self._populate_benchmark_results(valid_results, failures, rec)
        self._historico_bloqueado = False
        if do_historico and rec:
            # A tabela do histórico é sempre restaurada, mas "Aplicar"
            # só é habilitado quando a medição é deste hardware.
            try:
                atual = current_benchmark_hardware()
            except Exception:
                atual = None
            if not hardware_compatible(resultado.get("hardware"), atual):
                rec = {}
                self._historico_bloqueado = True
                invalid_reason = ("o hardware deste PC mudou (núcleos ou "
                                  "RAM); rode um novo benchmark")

        linhas = []
        if do_historico:
            carimbo = format_history_timestamp(resultado.get("finished_at"))
            if carimbo:
                linhas.append(f"Último benchmark executado em {carimbo}.")
        if rec:
            self.recommendation = rec
            self._recommendation_valid = True
        else:
            self.recommendation = {}
            self._recommendation_valid = False
        # Recomendação objetiva na grade (nome | -> | n threads): exibe
        # todas as medições; o Aplicar usa só os instalados.
        medidos = self._ideal_rows()
        self._fill_recommendation_frame(medidos)
        if not rec:
            linhas.append(
                "Recomendação inválida ou indisponível: "
                f"{invalid_reason or 'sem recomendação retornada'}.")
        if failures:
            linhas.append(f"Falhas: {len(failures)} medição(ões) não concluída(s).")
        if elapsed is not None:
            linhas.append(f"Tempo total: {_fmt_elapsed(elapsed)}")
        try:
            self.benchmark_var.set("\n".join(linhas))
            if elapsed is not None:
                self.benchmark_status_var.set(
                    f"Decorrido {_fmt_elapsed(elapsed)} · concluído")
        except tk.TclError:
            return
        if self._applicable_ideals():
            try:
                self.apply_button.configure(state="normal")
            except tk.TclError:
                pass

    def _ideal_rows(self):
        """(servidor, threads) ideal de cada modelo MEDIDO desta categoria."""
        ideais = ideal_threads_by_model(
            self.category, getattr(self, "_benchmark_valid_results", []))
        linhas = []
        for model_id in sorted(ideais):
            entry = LOCAL_ASR_CATALOG.get(model_id) or {}
            server = LOCAL_ASR_SERVER_BY_MODEL_ID.get(model_id)
            if entry.get("category") == self.category and server:
                linhas.append((server, ideais[model_id]))
        return linhas

    def _applicable_ideals(self):
        """Subconjunto aplicável agora: modelos INSTALADOS e hardware atual."""
        if getattr(self, "_historico_bloqueado", False):
            return []
        try:
            instalados = set(installed_model_ids(self.root_dir) or ())
        except Exception:
            instalados = set()
        servidor_para_modelo = {
            servidor: modelo
            for modelo, servidor in LOCAL_ASR_SERVER_BY_MODEL_ID.items()}
        return [
            (server, threads) for server, threads in self._ideal_rows()
            if servidor_para_modelo.get(server) in instalados
        ]

    def _apply_recommendation(self):
        # Aplica a thread IDEAL de cada modelo instalado medido no benchmark
        # (não só a do modelo vencedor da recomendação). Recusa sem apagar
        # a tabela quando nada é aplicável agora.
        aplicaveis = self._applicable_ideals()
        if not aplicaveis:
            try:
                self.apply_button.configure(state="disabled")
                self.benchmark_var.set(
                    "Nenhuma thread ideal aplicável: rode um novo benchmark "
                    "com modelos instalados.")
            except tk.TclError:
                pass
            return
        if self._on_apply_recommendations is not None:
            self._on_apply_recommendations(aplicaveis)
        else:
            for server, threads in aplicaveis:
                self.on_apply_recommendation(server, threads)
        try:
            self._refresh_thread_buttons()
        except (AttributeError, tk.TclError):
            # Método só existe quando o SigApp injeta/o diálogo é wiring do
            # app; nos testes isolados do painel é opcional.
            pass

    def _on_close(self):
        self._sync_jobs()
        self._sync_benchmark()
        benchmark_proprio = self._benchmark_running
        ativos = bool(self._jobs) or benchmark_proprio
        if ativos:
            if not messagebox.askyesno(
                "Modelos locais",
                "Há uma operação em andamento. Deseja cancelar e fechar?",
                parent=self,
            ):
                return
            for job in self._jobs.values():
                try:
                    job["cancel"].set()
                except Exception:
                    pass
            if benchmark_proprio:
                self._benchmark_cancel.set()
        # O registro global fica com o worker até o ``finally`` dele, para
        # que um diálogo reaberto adote o job em vez de duplicar. Aqui só
        # paramos o dreno (agendado unicamente na UI) e destruímos.
        self._destroyed = True
        timer, self._ui_timer = self._ui_timer, None
        if timer is not None:
            try:
                self.after_cancel(timer)
            except tk.TclError:
                pass
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass


def open_local_asr_dialog(parent, *, category: str, on_models_changed,
                         on_apply_recommendation, root_dir=None,
                         get_threads=None, on_threads_changed=None,
                         on_apply_recommendations=None):
    """Abre o modal de modelos locais (offline ou streaming)."""
    if category not in {"offline", "streaming"}:
        raise ValueError("category deve ser 'offline' ou 'streaming'")
    return LocalAsrDialog(
        parent,
        category=category,
        on_models_changed=on_models_changed,
        on_apply_recommendation=on_apply_recommendation,
        root_dir=root_dir,
        get_threads=get_threads,
        on_threads_changed=on_threads_changed,
        on_apply_recommendations=on_apply_recommendations,
    )