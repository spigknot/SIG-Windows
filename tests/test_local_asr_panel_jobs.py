"""Vacinas da seção 3 — jobs/modalidade/TclError/validador/GC/formatação.

Arquivo novo exigido pelo prompt de correções (seção 3 + cobertura
necessária da seção 6). Não tocar em test_local_asr_ui.py.
"""
from __future__ import annotations

import ast
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import local_asr_benchmark_history as hist
import local_asr_panel as panel
from local_asr_panel import LocalAsrDialog, open_local_asr_dialog


def _recommendation_rows(dialog):
    """Linhas da grade de recomendação: [(nome, valor), ...] na ordem."""
    frame = dialog.benchmark_recommendation_frame
    textos = []
    for filho in sorted(frame.winfo_children(),
                        key=lambda w: (w.grid_info()["row"],
                                       w.grid_info()["column"])):
        textos.append(filho.cget("text"))
    linhas = []
    for i in range(1, len(textos) - 2, 3):
        linhas.append((textos[i], textos[i + 2]))
    return linhas


def _card_texts(dialog, model_id):
    frame = dialog.cards[model_id]["frame"]
    out = []

    def visita(w):
        for filho in w.winfo_children():
            try:
                txt = filho.cget("text")
            except Exception:
                txt = ""
            if isinstance(txt, str) and txt:
                out.append(txt)
            visita(filho)

    visita(frame)
    return out


_SHARED_ROOT = None


def _get_shared_root():
    global _SHARED_ROOT
    if _SHARED_ROOT is not None:
        try:
            _SHARED_ROOT.winfo_exists()
            return _SHARED_ROOT
        except tk.TclError:
            _SHARED_ROOT = None
    _SHARED_ROOT = tk.Tk()
    _SHARED_ROOT.withdraw()
    return _SHARED_ROOT


class BasePainelTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = _get_shared_root()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        # Destruir ciclos dos widgets na thread Tk antes do próximo worker.
        import gc
        self.addCleanup(gc.collect)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Varredura global: testes com Thread simulada nunca liberam o
        # registro (worker real não roda); testes comportamentais dão join
        # antes do fim, então a varredura aqui é segura.
        self.addCleanup(panel._ACTIVE_MODEL_JOBS.clear)
        self.addCleanup(panel._ACTIVE_BENCHMARKS.clear)
        # O refresh do manifesto roda em worker ao abrir; nos testes ele é
        # substituído para não depender de rede (testes específicos trocam
        # este mock pelo comportamento que querem observar).
        self._manifest_patch = patch.object(
            panel, "refresh_manifest_cache_if_stale", return_value={},
            create=True)
        self._manifest_patch.start()
        self.addCleanup(self._manifest_patch.stop)
        self.root_dir = Path(self.tmp.name) / "asr"

    def abrir(self, category="offline"):
        dlg = open_local_asr_dialog(
            self.root, category=category, on_models_changed=Mock(),
            on_apply_recommendation=Mock(), root_dir=self.root_dir)
        self.addCleanup(lambda: self._fecha(dlg))
        self.root.update_idletasks()
        return dlg

    @staticmethod
    def _fecha(dlg):
        try:
            dlg._destroyed = True
            timer = getattr(dlg, "_ui_timer", None)
            try:
                dlg._ui_timer = None
            except Exception:
                pass
            if timer is not None:
                try:
                    dlg.after_cancel(timer)
                except tk.TclError:
                    pass
            try:
                dlg.grab_release()
            except tk.TclError:
                pass
            dlg.destroy()
        except tk.TclError:
            pass
        try:
            owned = set(map(id, dlg._jobs.values()))
            with panel._ACTIVE_JOBS_LOCK:
                for mid in [m for m, j in panel._ACTIVE_MODEL_JOBS.items()
                            if id(j) in owned]:
                    del panel._ACTIVE_MODEL_JOBS[mid]
                info = getattr(dlg, "_benchmark_info", None)
                key = getattr(dlg, "_bench_key", None)
                if (info is not None and key is not None
                        and panel._ACTIVE_BENCHMARKS.get(key) is info):
                    del panel._ACTIVE_BENCHMARKS[key]
        except Exception:
            pass
        try:
            dlg._jobs.clear()
        except Exception:
            pass
        try:
            dlg._benchmark_info = None
        except Exception:
            pass


class ModalidadeTest(BasePainelTest):
    def test_vars_tk_do_painel_tem_master_explicito(self):
        fonte = (ROOT / "src" / "local_asr_panel.py").read_text(
            encoding="utf-8")
        arv = ast.parse(fonte)
        tipos = {"StringVar", "BooleanVar", "IntVar", "DoubleVar"}
        chamadas = []
        for no in ast.walk(arv):
            if (isinstance(no, ast.Call) and isinstance(no.func, ast.Attribute)
                    and no.func.attr in tipos):
                chamadas.append(no)
        self.assertTrue(chamadas)
        for chamada in chamadas:
            self.assertTrue(
                any(kw.arg == "master" for kw in chamada.keywords),
                f"linha {chamada.lineno}: {chamada.func.attr} sem master=")

    def test_dialog_e_modal_grab_set(self):
        with patch.object(LocalAsrDialog, "grab_set") as grab:
            dlg = self.abrir()
            grab.assert_called_once_with()


class LayoutBenchmarkDireitaTest(BasePainelTest):
    def test_tela_pequena_limita_modal_sem_cortar_conteudo(self):
        with patch.object(LocalAsrDialog, 'winfo_screenheight', return_value=768), \
             patch.object(LocalAsrDialog, 'winfo_screenwidth', return_value=900):
            dlg = self.abrir('streaming')
            dlg._prepare_benchmark_bars(dlg.model_ids)
            self.root.update_idletasks()
            self.assertLessEqual(dlg.winfo_reqheight(), 688)
            self.assertLessEqual(dlg.winfo_reqwidth(), 880)
            # Sem corte: o conteúdo cabe inteiro (o texto introdutório dos
            # cartões saiu) ou aparece a rolagem vertical.
            cabe = dlg.winfo_reqheight() <= 688
            rola = bool(dlg.content_scroll_y.winfo_manager())
            self.assertTrue(cabe or rola, "conteúdo cortado sem rolagem")

    def test_tela_pequena_offline_quatro_modelos_sem_cortar_conteudo(self):
        with patch.object(LocalAsrDialog, 'winfo_screenheight', return_value=768), \
             patch.object(LocalAsrDialog, 'winfo_screenwidth', return_value=900):
            dlg = self.abrir('offline')
            dlg._prepare_benchmark_bars(dlg.model_ids)
            self.root.update_idletasks()
            self.assertEqual(len(dlg.cards), 4)
            self.assertLessEqual(dlg.winfo_reqheight(), 688)
            self.assertLessEqual(dlg.winfo_reqwidth(), 880)
            # Sem corte: cabe inteiro (cartão do TAGARELA usa a descrição
            # curta no lugar de Prós/Contras) ou aparece a rolagem.
            cabe_y = dlg.winfo_reqheight() <= 688
            rola_y = bool(dlg.content_scroll_y.winfo_manager())
            self.assertTrue(cabe_y or rola_y, "conteúdo cortado sem rolagem")
            cabe_x = dlg.winfo_reqwidth() <= 880
            rola_x = bool(dlg.content_scroll_x.winfo_manager())
            self.assertTrue(cabe_x or rola_x, "conteúdo cortado sem rolagem")

    def test_secao_benchmark_fica_a_direita_dos_cartoes_nos_dois_paineis(self):
        for category in ("offline", "streaming"):
            with self.subTest(category=category):
                dlg = self.abrir(category=category)
                self.root.update_idletasks()
                self.assertEqual(
                    dlg.cards_frame.grid_info()["column"], 0)
                self.assertEqual(
                    dlg.benchmark_section.grid_info()["column"], 1)
                self.assertEqual(
                    dlg.cards_frame.grid_info()["row"],
                    dlg.benchmark_section.grid_info()["row"])
                self.assertIs(dlg.benchmark_section.master,
                              dlg.cards_frame.master)
                self.assertEqual(str(dlg.benchmark_section.cget("text")),
                                 "Benchmark")


class ManifestRefreshTest(BasePainelTest):
    def test_abrir_inicia_refresh_do_manifesto(self):
        with patch.object(LocalAsrDialog, "_start_manifest_refresh",
                          Mock(return_value=None)) as inicio:
            self.abrir()
        inicio.assert_called_once_with()

    def test_worker_chama_store_e_atualiza_ui_pela_fila(self):
        dlg = self.abrir()
        publicado = []
        chamado = {}
        liberado = threading.Event()

        def falso_refresh(**kwargs):
            chamado.update(kwargs)
            liberado.set()
            return {}

        with patch.object(panel, "refresh_manifest_cache_if_stale",
                          side_effect=falso_refresh):
            with patch.object(dlg, "_post_ui",
                              side_effect=lambda fn: publicado.append(fn)):
                dlg._start_manifest_refresh()
                self.assertTrue(liberado.wait(timeout=5))
                limite = time.monotonic() + 5
                while not publicado and time.monotonic() < limite:
                    time.sleep(0.01)
        self.assertEqual(chamado, {"root_dir": dlg.root_dir})
        self.assertEqual(len(publicado), 1)
        with patch.object(dlg, "refresh", Mock()) as refresh:
            publicado[0]()
        refresh.assert_called_once_with()


class JobsKindRefreshTest(BasePainelTest):
    def test_toggle_download_registra_kind_download(self):
        dlg = self.abrir()
        with patch.object(panel, "download_model", return_value=None):
            with patch.object(threading, "Thread") as fio:
                fio.side_effect = lambda *a, **k: Mock(start=lambda: None)
                dlg._toggle_download("qualcomm_parakeet_p")
        self.assertIn("qualcomm_parakeet_p", dlg._jobs)
        self.assertEqual(dlg._jobs["qualcomm_parakeet_p"]["kind"], "download")
        dlg._jobs.clear()

    def test_refresh_download_mostra_pausar_e_excluir_usavel(self):
        dlg = self.abrir()
        dlg._jobs["qualcomm_parakeet_p"] = {
            "kind": "download", "cancel": threading.Event()}
        dlg.refresh()
        w = dlg.cards["qualcomm_parakeet_p"]
        self.assertEqual(str(w["download"].cget("text")), "Pausar")
        self.assertEqual(str(w["download"].cget("state")), "normal")
        # Como no Android, Excluir segue visível/habilitado no download.
        self.assertEqual(str(w["delete"].cget("text")), "Excluir")
        self.assertEqual(str(w["delete"].cget("state")), "normal")
        self.assertEqual(str(w["badge_var"].get()), "Baixando…")
        dlg._jobs.clear()

    def test_refresh_install_mostra_instalando_desabilitado(self):
        dlg = self.abrir()
        dlg._jobs["qualcomm_parakeet_p"] = {
            "kind": "install", "cancel": threading.Event()}
        dlg.refresh()
        w = dlg.cards["qualcomm_parakeet_p"]
        self.assertEqual(str(w["download"].cget("text")), "Instalando…")
        self.assertEqual(str(w["download"].cget("state")), "disabled")
        self.assertEqual(str(w["delete"].cget("state")), "disabled")
        # Durante instalação/exclusão o botão NÃO vira "Cancelar download".
        self.assertNotEqual(str(w["download"].cget("text")), "Cancelar download")
        dlg._jobs.clear()

    def test_refresh_delete_mostra_excluindo_desabilitado(self):
        dlg = self.abrir()
        dlg._jobs["tagarela_int8"] = {
            "kind": "delete", "cancel": threading.Event()}
        dlg.refresh()
        w = dlg.cards["tagarela_int8"]
        self.assertEqual(str(w["download"].cget("text")), "Excluindo…")
        self.assertEqual(str(w["download"].cget("state")), "disabled")
        self.assertEqual(str(w["delete"].cget("state")), "disabled")
        self.assertNotEqual(str(w["download"].cget("text")), "Cancelar download")
        dlg._jobs.clear()

    def test_start_install_registra_kind_install(self):
        dlg = self.abrir()
        with patch.object(panel, "install_model", return_value=self.root_dir):
            with patch.object(threading, "Thread") as fio:
                fio.side_effect = lambda *a, **k: Mock(start=lambda: None)
                dlg._start_install("qualcomm_parakeet_p")
        self.assertEqual(dlg._jobs["qualcomm_parakeet_p"]["kind"], "install")
        dlg._jobs.clear()

    def test_confirm_delete_registra_kind_delete(self):
        dlg = self.abrir(category="streaming")
        with patch.object(panel.messagebox, "askyesno", return_value=True):
            with patch.object(panel, "delete_model_files",
                              return_value={"freed_bytes": 1}):
                with patch.object(threading, "Thread") as fio:
                    fio.side_effect = lambda *a, **k: Mock(start=lambda: None)
                    with patch.object(dlg, "_post_ui",
                                      side_effect=lambda fn: fn()):
                        dlg._confirm_delete("nemotron_560ms_int8")
        self.assertEqual(dlg._jobs["nemotron_560ms_int8"]["kind"], "delete")
        dlg._jobs.clear()


class BenchmarkConflitoTest(BasePainelTest):
    def test_benchmark_desabilitado_com_job_install_ou_delete(self):
        dlg = self.abrir()
        dlg._jobs["qualcomm_parakeet_p"] = {
            "kind": "install", "cancel": threading.Event()}
        dlg.refresh()
        self.assertEqual(str(dlg.benchmark_button.cget("state")), "disabled")
        dlg._jobs.clear()
        dlg._jobs["qualcomm_parakeet_p"] = {
            "kind": "delete", "cancel": threading.Event()}
        dlg.refresh()
        self.assertEqual(str(dlg.benchmark_button.cget("state")), "disabled")
        dlg._jobs.clear()
        dlg.refresh()
        self.assertEqual(str(dlg.benchmark_button.cget("state")), "normal")

    def test_benchmark_permanece_com_download(self):
        dlg = self.abrir()
        dlg._jobs["qualcomm_parakeet_p"] = {
            "kind": "download", "cancel": threading.Event()}
        dlg.refresh()
        self.assertEqual(str(dlg.benchmark_button.cget("state")), "normal")
        dlg._jobs.clear()

    def test_start_install_bloqueado_com_benchmark_rodando(self):
        dlg = self.abrir()
        dlg._benchmark_running = True
        with patch.object(panel, "install_model") as inst:
            dlg._start_install("qualcomm_parakeet_p")
            inst.assert_not_called()
        self.assertNotIn("qualcomm_parakeet_p", dlg._jobs)

    def test_confirm_delete_bloqueado_com_benchmark_rodando(self):
        dlg = self.abrir(category="streaming")
        dlg._benchmark_running = True
        with patch.object(panel.messagebox, "askyesno",
                           return_value=True) as pergunta:
            with patch.object(panel, "delete_model_files") as apaga:
                dlg._confirm_delete("nemotron_560ms_int8")
                apaga.assert_not_called()
            pergunta.assert_not_called()
        self.assertNotIn("nemotron_560ms_int8", dlg._jobs)

    def test_start_benchmark_bloqueado_com_job_install(self):
        dlg = self.abrir()
        dlg._jobs["qualcomm_parakeet_p"] = {
            "kind": "install", "cancel": threading.Event()}
        with patch.object(panel, "ensure_benchmark_audio") as bench:
            dlg._start_benchmark()
            bench.assert_not_called()
        self.assertFalse(dlg._benchmark_running)
        dlg._jobs.clear()


class PostUiTclTest(BasePainelTest):
    def test_post_ui_existe_e_nao_levanta_destruido(self):
        dlg = self.abrir()
        self.assertTrue(hasattr(dlg, "_post_ui"))
        dlg._destroyed = True
        chamado = Mock()
        dlg._post_ui(chamado)  # não deve levantar nem agendar
        self.root.update_idletasks()
        chamado.assert_not_called()

    def test_post_ui_nao_levanta_se_janela_sumiu(self):
        dlg = self.abrir()
        with patch.object(dlg, "winfo_exists", return_value=False):
            dlg._post_ui(Mock())  # só enfileira; dreno descarta sem erro
        self.root.update()

    def test_post_ui_nao_chama_tk(self):
        fonte = (ROOT / "src" / "local_asr_panel.py").read_text(encoding="utf-8")
        arv = ast.parse(fonte)
        no = next(n for n in ast.walk(arv)
                  if isinstance(n, ast.FunctionDef) and n.name == "_post_ui")
        corpo = ast.dump(no)
        for proibido in ("after", "after_cancel", "winfo_exists", "configure",
                         "grab_set", "destroy"):
            self.assertNotIn(f"'{proibido}'", corpo,
                             f"_post_ui não pode chamar Tk ({proibido})")

    def test_set_progress_usa_post_ui_e_seguro_destruido(self):
        dlg = self.abrir()
        with patch.object(dlg, "_post_ui") as poste:
            dlg._set_progress("qualcomm_parakeet_p", 1, 2, "x.onnx")
            poste.assert_called_once()
        dlg._destroyed = True
        dlg._set_progress("qualcomm_parakeet_p", 1, 2, "x.onnx")
        self.root.update_idletasks()  # sem TclError

    def test_done_apos_fechar_nao_levanta_tclerror(self):
        dlg = self.abrir()
        dlg._jobs["qualcomm_parakeet_p"] = {
            "kind": "download", "cancel": threading.Event()}
        dlg._on_close_fechar_silencioso = None
        with patch.object(panel.messagebox, "askyesno", return_value=True):
            with patch.object(panel.messagebox, "showerror") as erro:
                dlg._on_close()
                # Callbacks pendentes do worker devem ser no-op, sem TclError.
                dlg._download_done("qualcomm_parakeet_p", "boom")
                dlg._install_done("qualcomm_parakeet_p", "boom")
                dlg._delete_done("qualcomm_parakeet_p", "boom")
                self.root.update_idletasks()
                erro.assert_not_called()

    def test_download_done_usa_post_ui_no_worker(self):
        fonte = (ROOT / "src" / "local_asr_panel.py").read_text(encoding="utf-8")
        arv = ast.parse(fonte)
        for nome in ("_toggle_download", "_start_install", "_confirm_delete",
                     "_start_benchmark"):
            no = next(n for n in ast.walk(arv)
                      if isinstance(n, ast.FunctionDef) and n.name == nome)
            corpo = ast.dump(no)
            self.assertIn("_post_ui", corpo,
                          f"{nome} deveria agendar conclusão via _post_ui")

    def test_worker_nao_toca_tk_direto(self):
        fonte = (ROOT / "src" / "local_asr_panel.py").read_text(encoding="utf-8")
        arv = ast.parse(fonte)
        proibidos = {"configure", "cget", "pack", "pack_forget", "set",
                      "showerror", "showinfo", "askyesno", "after",
                      "after_cancel", "winfo_exists", "grab_set", "destroy",
                      "grab_release"}
        # threading.Event (cancel/done) usa .set()/.is_set() — não é Tk.
        eventos = {"cancel", "done"}
        for nome in ("_toggle_download", "_start_install", "_confirm_delete",
                     "_start_benchmark"):
            no = next(n for n in ast.walk(arv)
                      if isinstance(n, ast.FunctionDef) and n.name == nome)
            for sub in ast.walk(no):
                if isinstance(sub, ast.FunctionDef) and sub.name == "worker":
                    for chamada in ast.walk(sub):
                        if isinstance(chamada, ast.Attribute):
                            if (chamada.attr in {"set", "is_set", "clear", "wait"}
                                    and isinstance(chamada.value, ast.Name)
                                    and chamada.value.id in eventos):
                                continue
                            self.assertNotIn(
                                chamada.attr, proibidos,
                                f"{nome}.worker toca Tk direto ({chamada.attr})")

    def test_benchmark_progresso_e_done_usam_post_ui(self):
        fonte = (ROOT / "src" / "local_asr_panel.py").read_text(encoding="utf-8")
        arv = ast.parse(fonte)
        bench = next(n for n in ast.walk(arv)
                     if isinstance(n, ast.FunctionDef)
                     and n.name == "_start_benchmark")
        self.assertIn("_post_ui", ast.dump(bench))


class PostUiQueueTest(BasePainelTest):
    """Fila drenada na UI: worker nunca chama Tk; mainloop entrega."""

    def _bombear_ate(self, evento, timeout=10.0):
        import time
        limite = time.monotonic() + timeout
        while not evento.is_set() and time.monotonic() < limite:
            self.root.update()
            time.sleep(0.01)
        return evento.is_set()

    def test_post_de_worker_executa_na_main_thread_sem_after_fora(self):
        import time
        dlg = self.abrir()
        main_ident = threading.get_ident()
        after_idents = []
        original_after = dlg.after

        def after_espiao(*args, **kwargs):
            after_idents.append(threading.get_ident())
            return original_after(*args, **kwargs)

        resultado = {}
        executou = threading.Event()
        worker_ident = {}

        def fn():
            resultado["ident"] = threading.get_ident()
            executou.set()

        def worker():
            worker_ident["ident"] = threading.get_ident()
            with patch.object(dlg, "after", after_espiao):
                dlg._post_ui(fn)

        fio = threading.Thread(target=worker, daemon=True)
        fio.start()
        fio.join(timeout=10)
        self.assertFalse(fio.is_alive())
        self.assertTrue(self._bombear_ate(executou),
                        "dreno da UI não executou o callback")
        self.assertEqual(resultado["ident"], main_ident)
        self.assertNotEqual(resultado["ident"], worker_ident["ident"])
        self.assertNotIn(worker_ident["ident"], after_idents)

    def test_dreno_reagenda_apos_excecao_e_executa_callback_seguinte(self):
        dlg = self.abrir()
        executou = threading.Event()

        def boom():
            raise RuntimeError("boom-fn")

        dlg._ui_queue.put(boom)
        dlg._ui_queue.put(executou.set)
        with self.assertRaises(RuntimeError):
            dlg._drain_ui_queue()
        self.assertIsNotNone(dlg._ui_timer)
        self.assertTrue(self._bombear_ate(executou),
                        "callback seguinte ao erro não executou no próximo dreno")

    def test_dreno_nao_engole_excecao_de_fn(self):
        dlg = self.abrir()

        def boom():
            raise RuntimeError("boom-fn")

        dlg._ui_queue.put(boom)
        with self.assertRaises(RuntimeError):
            dlg._drain_ui_queue()

    def test_dreno_propaganda_tclerror_sem_destruicao(self):
        dlg = self.abrir()

        def tcl():
            raise tk.TclError("tcl-fn")

        dlg._ui_queue.put(tcl)
        with self.assertRaises(tk.TclError):
            dlg._drain_ui_queue()

    def test_callback_descartado_apos_destruir_sem_erro(self):
        dlg = self.abrir()
        chamado = Mock()
        dlg._destroyed = True
        dlg._post_ui(chamado)  # descarta, sem Tk
        self.root.update()
        chamado.assert_not_called()

    def test_timer_agendado_na_ui_e_cancelado_no_fecho(self):
        dlg = self.abrir()
        self.assertIsNotNone(dlg._ui_timer)
        with patch.object(panel.messagebox, "askyesno"):
            dlg._on_close()
        self.assertTrue(dlg._destroyed)
        self.assertIsNone(dlg._ui_timer)


class ReopenJobGuardTest(BasePainelTest):
    """Reabrir antes do worker terminar: adota, nunca duplica."""

    def test_claim_release_global(self):
        job_a = {"kind": "download", "cancel": threading.Event()}
        job_b = {"kind": "download", "cancel": threading.Event()}
        self.assertTrue(panel._claim_job("qualcomm_parakeet_p", job_a))
        self.assertFalse(panel._claim_job("qualcomm_parakeet_p", job_b))
        panel._release_job("qualcomm_parakeet_p", job_b)  # objeto errado
        self.assertIs(panel._active_job("qualcomm_parakeet_p"), job_a)
        panel._release_job("qualcomm_parakeet_p", job_a)
        self.assertIsNone(panel._active_job("qualcomm_parakeet_p"))

    def test_reabrir_antes_de_terminar_nao_duplica(self):
        import time
        entrou = threading.Event()
        libera = threading.Event()
        chamadas = []

        def download_lento(model_id, *, root_dir=None, cancel_event=None,
                           progress_cb=None):
            chamadas.append(model_id)
            if len(chamadas) == 1:
                entrou.set()
                self.assertTrue(libera.wait(timeout=15),
                                "worker não foi liberado")
                return None
            return None

        dlg_a = self.abrir()
        with patch.object(panel, "download_model",
                          side_effect=download_lento):
            dlg_a._toggle_download("qualcomm_parakeet_p")
            self.assertTrue(entrou.wait(timeout=10))
            # Fecha com job ativo: cancela, mas o worker lento ainda detém
            # o registro global até o finally.
            with patch.object(panel.messagebox, "askyesno",
                              return_value=True):
                dlg_a._on_close()
            self.assertTrue(dlg_a._destroyed)
            # Reabre antes do término: adota o job, sem novo worker.
            dlg_b = self.abrir()
            self.root.update()
            w = dlg_b.cards["qualcomm_parakeet_p"]
            self.assertEqual(str(w["download"].cget("text")), "Pausar")
            n_antes = len(chamadas)
            dlg_b._toggle_download("qualcomm_parakeet_p")  # cancela, não duplica
            time.sleep(0.2)
            self.assertEqual(len(chamadas), n_antes)
            libera.set()
            limite = time.monotonic() + 15
            while panel._active_job("qualcomm_parakeet_p") is not None \
                    and time.monotonic() < limite:
                time.sleep(0.05)
            self.assertIsNone(panel._active_job("qualcomm_parakeet_p"),
                              "job global não foi liberado pelo finally")
            self.root.update()
            dlg_b.refresh()
            w2 = dlg_b.cards["qualcomm_parakeet_p"]
            self.assertEqual(str(w2["download"].cget("text")), "Baixar")

    def test_job_adotado_limpa_sozinho_quando_worker_termina(self):
        entrou = threading.Event()
        libera = threading.Event()

        def download_lento(model_id, *, root_dir=None, cancel_event=None,
                           progress_cb=None):
            entrou.set()
            libera.wait(timeout=15)
            return None

        dlg_a = self.abrir()
        with patch.object(panel, "download_model",
                          side_effect=download_lento):
            dlg_a._toggle_download("qualcomm_parakeet_p")
            self.assertTrue(entrou.wait(timeout=10))
            with patch.object(panel.messagebox, "askyesno",
                              return_value=True):
                dlg_a._on_close()
            dlg_b = self.abrir()
            self.root.update()
            w = dlg_b.cards["qualcomm_parakeet_p"]
            self.assertEqual(str(w["download"].cget("text")), "Pausar")
            # Drena o refresh do manifesto da abertura antes de liberar:
            # o que vier depois só pode vir do dreno periódico.
            limite = time.monotonic() + 0.5
            while time.monotonic() < limite:
                self.root.update()
                time.sleep(0.01)
            self.assertEqual(
                str(dlg_b.cards["qualcomm_parakeet_p"]["download"].cget("text")),
                "Pausar")
            libera.set()
            limite = time.monotonic() + 15
            while time.monotonic() < limite:
                self.root.update()
                w = dlg_b.cards["qualcomm_parakeet_p"]
                if str(w["download"].cget("text")) == "Baixar":
                    break
                time.sleep(0.02)
            self.assertEqual(str(w["download"].cget("text")), "Baixar",
                             "job adotado concluído não limpou a tela sozinho")
            self.assertNotIn("qualcomm_parakeet_p", dlg_b._jobs)


class ThreadStartFailureTest(BasePainelTest):
    """Thread.start() falhando libera o registro e não trava o botão."""

    def test_download_thread_start_falha_libera_job(self):
        dlg = self.abrir()
        with patch.object(panel, "download_model", return_value=None):
            with patch.object(threading.Thread, "start",
                              side_effect=RuntimeError("synthetic")):
                with patch.object(panel.messagebox, "showerror") as erro:
                    dlg._toggle_download("qualcomm_parakeet_p")
        self.assertNotIn("qualcomm_parakeet_p", dlg._jobs)
        self.assertIsNone(panel._active_job("qualcomm_parakeet_p"))
        erro.assert_called_once()
        w = dlg.cards["qualcomm_parakeet_p"]
        self.assertEqual(str(w["download"].cget("text")), "Baixar")

    def test_install_thread_start_falha_libera_job(self):
        dlg = self.abrir()
        with patch.object(panel, "install_model",
                          return_value=self.root_dir):
            with patch.object(threading.Thread, "start",
                              side_effect=RuntimeError("synthetic")):
                with patch.object(panel.messagebox, "showerror") as erro:
                    dlg._start_install("qualcomm_parakeet_p")
        self.assertNotIn("qualcomm_parakeet_p", dlg._jobs)
        self.assertIsNone(panel._active_job("qualcomm_parakeet_p"))
        erro.assert_called_once()

    def test_delete_thread_start_falha_libera_job(self):
        dlg = self.abrir(category="streaming")
        with patch.object(panel.messagebox, "askyesno", return_value=True):
            with patch.object(panel, "delete_model_files",
                              return_value={"freed_bytes": 1}):
                with patch.object(threading.Thread, "start",
                                  side_effect=RuntimeError("synthetic")):
                    with patch.object(panel.messagebox,
                                      "showerror") as erro:
                        # O início do delete é encadeado pela fila UI;
                        # executar na hora reproduz a falha de start.
                        with patch.object(dlg, "_post_ui",
                                          side_effect=lambda fn: fn()):
                            dlg._confirm_delete("nemotron_560ms_int8")
        self.assertNotIn("nemotron_560ms_int8", dlg._jobs)
        self.assertIsNone(panel._active_job("nemotron_560ms_int8"))
        erro.assert_called_once()

    def test_benchmark_thread_start_falha_libera_registro(self):
        dlg = self.abrir()
        with patch.object(threading.Thread, "start",
                          side_effect=RuntimeError("synthetic")):
            dlg._start_benchmark()
        self.assertIsNone(panel._active_benchmark(dlg._bench_key))
        self.assertFalse(dlg._benchmark_running)
        self.assertIsNone(dlg._benchmark_info)
        self.assertEqual(str(dlg.benchmark_button.cget("state")), "normal")
        self.assertIn("Falha", dlg.benchmark_var.get())


class BenchmarkSharedTest(BasePainelTest):
    """Benchmark compartilhado por raiz: fechar/reabrir não duplica."""

    def _bombear(self, segundos=0.2):
        limite = time.monotonic() + segundos
        while time.monotonic() < limite:
            self.root.update()
            time.sleep(0.01)

    def _esperar(self, condicao, timeout=15.0):
        limite = time.monotonic() + timeout
        while time.monotonic() < limite:
            self.root.update()
            try:
                if condicao():
                    return True
            except tk.TclError:
                pass
            time.sleep(0.02)
        return False

    def test_bench_key_normaliza_mesma_raiz(self):
        base = Path(self.tmp.name)
        self.assertEqual(panel._bench_key(str(base)),
                         panel._bench_key(base))
        self.assertNotEqual(panel._bench_key(base),
                            panel._bench_key(base / "outra"))
        self.assertEqual(panel._bench_key(None), "<default>")

    def test_claim_benchmark_global(self):
        info_a = {"cancel": threading.Event(), "done": threading.Event()}
        info_b = {"cancel": threading.Event(), "done": threading.Event()}
        self.assertTrue(panel._benchmark_claim("raiz-x", info_a))
        self.assertFalse(panel._benchmark_claim("raiz-x", info_b))
        panel._benchmark_release("raiz-x", info_b)  # objeto errado: mantém
        self.assertIs(panel._active_benchmark("raiz-x"), info_a)
        panel._benchmark_release("raiz-x", info_a)
        self.assertIsNone(panel._active_benchmark("raiz-x"))

    def _info_manual(self, category):
        return {
            "category": category,
            "cancel": threading.Event(), "done": threading.Event(),
            "resultado": None, "erro": None, "modelos": [],
            "progress": {}, "total": 0, "pontos": [],
            "started_at": time.monotonic(),
        }

    def test_mesma_categoria_e_adotada_ao_reabrir(self):
        info = self._info_manual("streaming")
        self.assertTrue(panel._benchmark_claim("raiz-cat", info))
        dlg = self.abrir(category="streaming")
        dlg._bench_key = "raiz-cat"
        dlg._sync_benchmark()
        self.assertTrue(dlg._benchmark_running)
        self.assertIs(dlg._benchmark_info, info)
        self.assertEqual(str(dlg.benchmark_button.cget("text")),
                         "Cancelar teste")

    def test_outra_categoria_nao_e_adotada_e_bloqueia_novo_teste(self):
        info = self._info_manual("offline")
        self.assertTrue(panel._benchmark_claim("raiz-cat2", info))
        dlg = self.abrir(category="streaming")
        dlg._bench_key = "raiz-cat2"
        dlg._sync_benchmark()
        dlg.refresh()
        self.assertFalse(dlg._benchmark_running)
        self.assertIsNone(dlg._benchmark_info)
        self.assertIn("outra categoria",
                      dlg.benchmark_var.get().lower())
        self.assertEqual(str(dlg.benchmark_button.cget("state")),
                         "disabled")
        dlg._start_benchmark()
        self.assertIs(panel._active_benchmark("raiz-cat2"), info)
        self.assertFalse(dlg._benchmark_running)

    def test_outra_categoria_ao_terminar_reabilita_botao_sozinho(self):
        info = self._info_manual("offline")
        self.assertTrue(panel._benchmark_claim("raiz-cat-fim", info))
        dlg = self.abrir(category="streaming")
        dlg._bench_key = "raiz-cat-fim"
        dlg._sync_benchmark()
        dlg.refresh()
        self.assertEqual(str(dlg.benchmark_button.cget("state")),
                         "disabled")
        self._bombear(0.3)  # drena refresh da abertura; nada deve mudar ainda
        self.assertEqual(str(dlg.benchmark_button.cget("state")),
                         "disabled")
        panel._benchmark_release("raiz-cat-fim", info)
        info["done"].set()
        ok = self._esperar(
            lambda: str(dlg.benchmark_button.cget("state")) == "normal")
        self.assertTrue(ok, "botão não reabilitou ao fim do outro benchmark")

    def _falsos_benchmark(self, chamadas, entrou, libera):
        def falso_audio(**kwargs):
            alvo = Path(self.tmp.name) / "bench.wav"
            alvo.write_bytes(b"\x00" * 44)
            return alvo

        def falso_run(*args, **kwargs):
            chamadas.append(1)
            cancel = kwargs.get("cancel_event")
            entrou.set()
            # Worker lento determinístico: bloqueia em `libera` IGNORANDO
            # o cancel (senão o _on_close com cancel libera o registro
            # antes de reabrir e não há nada a adotar). O cancel só é
            # honrado após a liberação.
            libera.wait(15)
            if cancel is not None and cancel.is_set():
                return None
            return {"results": [],
                    "recommendation": {
                        "recommended_model_id": "qualcomm_parakeet_p",
                        "recommended_threads": 4,
                        "recommended_server_name": "local_x",
                        "needs_install": True,
                        "reason": "ok"}}
        return falso_audio, falso_run

    def test_reabrir_benchmark_nao_duplica_e_cancela_compartilhado(self):
        chamadas, entrou, libera = [], threading.Event(), threading.Event()
        falso_audio, falso_run = self._falsos_benchmark(
            chamadas, entrou, libera)
        dlg_a = self.abrir()
        with patch.object(panel, "ensure_benchmark_audio",
                          side_effect=falso_audio):
            with patch.object(panel, "run_local_asr_benchmark",
                              side_effect=falso_run):
                dlg_a._start_benchmark()
                self.assertTrue(entrou.wait(timeout=10))
                # Fecha com benchmark ativo: cancela o evento compartilhado,
                # mas o worker lento ainda detém o registro global.
                with patch.object(panel.messagebox, "askyesno",
                                  return_value=True):
                    dlg_a._on_close()
                # Reabre antes do término: adota, sem novo worker.
                dlg_b = self.abrir()
                self.root.update()
                self.assertTrue(dlg_b._benchmark_running)
                # O fechamento do diálogo anterior já pediu o cancelamento
                # do evento compartilhado: o adotante mostra o estado.
                self.assertEqual(str(dlg_b.benchmark_button.cget("text")),
                                 "Cancelando teste...")
                self.assertEqual(len(chamadas), 1)
                # Apertar de novo cancela (não inicia outro).
                dlg_b.benchmark_button.invoke()
                self.assertEqual(len(chamadas), 1)
                libera.set()
                ok = self._esperar(
                    lambda: "cancelado" in str(
                        dlg_b.benchmark_var.get()).lower())
                self.assertTrue(ok, "adotante deveria mostrar cancelamento")
                self.assertEqual(len(chamadas), 1)
                self.assertIsNone(
                    panel._active_benchmark(dlg_b._bench_key))

    def test_benchmark_resultado_entregue_no_reaberto(self):
        chamadas, entrou, libera = [], threading.Event(), threading.Event()
        falso_audio, falso_run = self._falsos_benchmark(
            chamadas, entrou, libera)
        dlg_a = self.abrir()
        with patch.object(panel, "ensure_benchmark_audio",
                          side_effect=falso_audio):
            with patch.object(panel, "run_local_asr_benchmark",
                              side_effect=falso_run):
                dlg_a._start_benchmark()
                self.assertTrue(entrou.wait(timeout=10))
                # Fecha sem cancelar (derruba só o dreno): o worker segue.
                timer, dlg_a._ui_timer = dlg_a._ui_timer, None
                if timer is not None:
                    try:
                        dlg_a.after_cancel(timer)
                    except tk.TclError:
                        pass
                dlg_a._destroyed = True
                try:
                    dlg_a.destroy()
                except tk.TclError:
                    pass
                dlg_b = self.abrir()
                self.root.update()
                self.assertTrue(dlg_b._benchmark_running)
                libera.set()
                ok = self._esperar(
                    lambda: not dlg_b._benchmark_running
                    and "Recomendação" in dlg_b.benchmark_var.get())
                self.assertTrue(ok, "resultado deveria chegar ao reaberto")
                self.assertEqual(len(chamadas), 1)
                self.assertFalse(dlg_b._benchmark_running)

    def test_install_delete_bloqueados_com_benchmark_global(self):
        chamadas, entrou, libera = [], threading.Event(), threading.Event()
        falso_audio, falso_run = self._falsos_benchmark(
            chamadas, entrou, libera)
        dlg_a = self.abrir()
        try:
            with patch.object(panel, "ensure_benchmark_audio",
                              side_effect=falso_audio):
                with patch.object(panel, "run_local_asr_benchmark",
                                  side_effect=falso_run):
                    dlg_a._start_benchmark()
                    self.assertTrue(entrou.wait(timeout=10))
                    dlg_b = self.abrir()
                    with patch.object(panel, "install_model") as inst:
                        dlg_b._start_install("qualcomm_parakeet_p")
                        inst.assert_not_called()
                    with patch.object(panel.messagebox, "askyesno",
                                      return_value=True) as pergunta:
                        with patch.object(panel, "delete_model_files") as apg:
                            dlg_b._confirm_delete("qualcomm_parakeet_p")
                            apg.assert_not_called()
                        pergunta.assert_not_called()
        finally:
            libera.set()
            self._esperar(
                lambda: panel._active_benchmark(dlg_a._bench_key) is None)


class BenchmarkProgressTest(BasePainelTest):
    """Barras por modelo: ordem do teste, percentual truncado e fechamento."""

    def test_barras_seguem_a_ordem_do_payload(self):
        dlg = self.abrir(category="streaming")
        # Payload fora da ordem do catálogo: as barras acompanham o teste.
        dlg._prepare_benchmark_bars(
            ["nemotron_1120ms_int8", "nemotron_320ms_int8"])
        self.assertEqual(list(dlg._bench_bar_rows),
                         ["nemotron_1120ms_int8", "nemotron_320ms_int8"])

    def test_percentual_trunca_um_sexto_para_16(self):
        dlg = self.abrir(category="streaming")
        dlg._prepare_benchmark_bars(["nemotron_320ms_int8"])
        dlg._benchmark_info = {
            "modelos": ["nemotron_320ms_int8"],
            "progress": {"nemotron_320ms_int8": 1},
            "total": 6,
        }
        dlg._sync_benchmark_progress()
        valor, rotulo = dlg._bench_bar_rows["nemotron_320ms_int8"]
        self.assertEqual(int(valor.get()), 16)
        self.assertEqual(rotulo.get(), "16% (1/6)")

    def test_finish_sincroniza_100_antes_de_limpar_info(self):
        dlg = self.abrir(category="streaming")
        dlg._prepare_benchmark_bars(["nemotron_320ms_int8"])
        info = {
            "modelos": ["nemotron_320ms_int8"],
            "progress": {"nemotron_320ms_int8": 6},
            "total": 6,
            "resultado": None,
            "erro": None,
        }
        dlg._benchmark_info = info
        dlg._benchmark_running = True
        dlg._finish_benchmark(info)
        valor, rotulo = dlg._bench_bar_rows["nemotron_320ms_int8"]
        self.assertEqual(int(valor.get()), 100)
        self.assertEqual(rotulo.get(), "100% (6/6)")
        self.assertIsNone(dlg._benchmark_info)

    def test_sem_total_barra_aguarda_em_vez_de_mostrar_zero_zero(self):
        dlg = self.abrir(category="streaming")
        dlg._prepare_benchmark_bars(["nemotron_320ms_int8"])
        dlg._benchmark_info = {
            "modelos": ["nemotron_320ms_int8"], "progress": {},
            "total": 0, "pontos": [], "started_at": time.monotonic(),
        }
        dlg._sync_benchmark_progress()
        _valor, rotulo = dlg._bench_bar_rows["nemotron_320ms_int8"]
        self.assertEqual(rotulo.get(), "Aguardando")

    def test_andamento_mostra_decorrido_estimativa_e_threads_atuais(self):
        dlg = self.abrir(category="streaming")
        dlg._prepare_benchmark_bars(["nemotron_320ms_int8"])
        dlg._benchmark_info = {
            "modelos": ["nemotron_320ms_int8"],
            "pontos": [1, 2, 4, 6, 8, 10],
            "progress": {"nemotron_320ms_int8": 3},
            "total": 6,
            "current_model_id": "nemotron_320ms_int8",
            "current_threads": 6,
            "started_at": time.monotonic() - 60,
        }
        dlg._sync_benchmark_progress()
        texto = dlg.benchmark_status_var.get()
        self.assertIn("Decorrido 01:00", texto)
        self.assertIn("restante estimado 01:00", texto)
        self.assertIn("6 threads", texto)
        _valor, rotulo = dlg._bench_bar_rows["nemotron_320ms_int8"]
        self.assertIn("6 threads", rotulo.get())

    def test_sem_ponto_concluido_estimativa_fica_em_espera(self):
        dlg = self.abrir(category="streaming")
        dlg._prepare_benchmark_bars(["nemotron_320ms_int8"])
        dlg._benchmark_info = {
            "modelos": ["nemotron_320ms_int8"],
            "pontos": [1, 2, 4], "progress": {}, "total": 3,
            "started_at": time.monotonic() - 30,
        }
        dlg._sync_benchmark_progress()
        texto = dlg.benchmark_status_var.get()
        self.assertIn("Decorrido 00:30", texto)
        self.assertIn("estimando", texto)

    def test_pedir_cancelamento_muda_botao_e_impede_repeticao(self):
        dlg = self.abrir(category="streaming")
        cancel = threading.Event()
        dlg._benchmark_info = {
            "cancel": cancel, "done": threading.Event(),
            "modelos": [], "progress": {}, "total": 0, "pontos": [],
            "started_at": time.monotonic(),
        }
        dlg._benchmark_running = True
        dlg._benchmark_cancel = cancel
        dlg._request_benchmark_cancel()
        self.assertTrue(cancel.is_set())
        self.assertEqual(str(dlg.benchmark_button.cget("text")),
                         "Cancelando teste...")
        self.assertEqual(str(dlg.benchmark_button.cget("state")),
                         "disabled")
        self.assertIn("cancelando", dlg.benchmark_status_var.get().lower())
        dlg._request_benchmark_cancel()


class BenchmarkResultsTableTest(BasePainelTest):
    def test_offline_tres_barras_progresso_e_recomendacao_ptbr(self):
        dlg = self.abrir(category="offline")
        modelos = [
            "qualcomm_parakeet_p", "tagarela_int8",
            "parakeet_ptbr_30s_int8",
        ]
        dlg._prepare_benchmark_bars(modelos)
        self.assertEqual(list(dlg._bench_bar_rows), modelos)
        dlg._benchmark_info = {
            "modelos": modelos,
            "pontos": [1, 2, 4, 8],
            "progress": {
                "qualcomm_parakeet_p": 4,
                "tagarela_int8": 2,
                "parakeet_ptbr_30s_int8": 1,
            },
            "total": 4,
            "current_model_id": "parakeet_ptbr_30s_int8",
            "current_threads": 8,
            "started_at": time.monotonic() - 30,
        }
        dlg._sync_benchmark_progress()
        esperados = {
            "qualcomm_parakeet_p": (100, "100% (4/4)"),
            "tagarela_int8": (50, "50% (2/4)"),
            "parakeet_ptbr_30s_int8": (25, "25% (1/4) · 8 threads"),
        }
        for model_id, (pct, texto) in esperados.items():
            valor, rotulo = dlg._bench_bar_rows[model_id]
            self.assertEqual(int(valor.get()), pct)
            self.assertEqual(rotulo.get(), texto)
        self.assertIn("Parakeet PT-BR 30s", dlg.benchmark_status_var.get())
    def _resultado_valido(self):
        return {
            "results": [
                {"model_id": "nemotron_320ms_int8", "threads": 2,
                 "speed_x": 1.8, "rtf": 0.556,
                 "chunk_p95_ms": 230, "pct_on_time": 100.0},
                {"model_id": "nemotron_560ms_int8", "threads": 4,
                 "speed_x": 3.1, "rtf": 0.323,
                 "chunk_p95_ms": 190, "pct_on_time": 100.0},
            ],
            "failures": [
                {"model_id": "nemotron_560ms_int8", "threads": 6,
                 "error": "boom no carregamento"},
            ],
            "recommendation": {
                "recommended_model_id": "nemotron_560ms_int8",
                "recommended_threads": 4,
                "recommended_server_name": "local_nemotron_560ms",
                "needs_install": False,
                "reason": "medido neste PC",
            },
        }

    @staticmethod
    def _valores(dlg):
        return [
            dlg.benchmark_results.item(iid, "values")
            for iid in dlg.benchmark_results.get_children()
        ]

    def test_tabela_limitada_rolavel_por_categoria(self):
        streaming = self.abrir(category="streaming")
        self.assertEqual(int(streaming.benchmark_results.cget("height")), 8)
        self.assertTrue(streaming.benchmark_results.cget("yscrollcommand"))
        self.assertIn("yview", str(
            streaming.benchmark_results_scroll.cget("command")))
        colunas = [str(c) for c in streaming.benchmark_results.cget(
            "columns")]
        self.assertIn("p95", colunas)
        self.assertIn("prazo", colunas)
        offline = self.abrir(category="offline")
        colunas_off = [str(c) for c in offline.benchmark_results.cget(
            "columns")]
        self.assertNotIn("p95", colunas_off)

    def test_renderiza_validos_e_falhas_e_destaca_recomendacao(self):
        dlg = self.abrir(category="streaming")
        instalados = {"nemotron_320ms_int8", "nemotron_560ms_int8"}
        with patch.object(panel, "installed_model_ids",
                          return_value=instalados):
            dlg._render_benchmark_result(self._resultado_valido(), None)
        valores = self._valores(dlg)
        textos = " ".join(" ".join(map(str, v)) for v in valores)
        self.assertEqual(len(valores), 3)
        self.assertIn("boom no carregamento", textos)
        destacados = [
            dlg.benchmark_results.item(iid, "values")
            for iid in dlg.benchmark_results.get_children()
            if "recommended" in dlg.benchmark_results.item(iid, "tags")
        ]
        # TODAS as linhas ideais ficam destacadas (320 -> 2, 560 -> 4).
        self.assertEqual(len(destacados), 2)
        textos_destacados = " ".join(
            " ".join(map(str, v)) for v in destacados)
        self.assertIn("Local (Nemotron 320 ms)", textos_destacados)
        self.assertIn("Local (Nemotron 560 ms)", textos_destacados)
        destacados_320 = [
            v for v in destacados if "Local (Nemotron 320 ms)" in str(v)]
        self.assertEqual(int(destacados_320[0][1]), 2)
        self.assertEqual(str(dlg.apply_button.cget("state")), "normal")
        self.assertIn(("Local (Nemotron 560 ms)", "4 threads"),
                      _recommendation_rows(dlg))

    def test_offline_tres_modelos_falha_e_recomendacao_ptbr(self):
        dlg = self.abrir(category="offline")
        resultado = {
            "results": [
                {"model_id": "qualcomm_parakeet_p", "threads": 4,
                 "speed_x": 9.5, "rtf": 0.105},
                {"model_id": "qualcomm_parakeet_p", "threads": 8,
                 "speed_x": 10.0, "rtf": 0.1},
                {"model_id": "tagarela_int8", "threads": 2,
                 "speed_x": 7.9, "rtf": 0.127},
                {"model_id": "tagarela_int8", "threads": 8,
                 "speed_x": 8.0, "rtf": 0.125},
                {"model_id": "parakeet_ptbr_30s_int8", "threads": 4,
                 "speed_x": 12.0, "rtf": 0.083},
            ],
            "failures": [
                {"model_id": "qualcomm_parakeet_p", "threads": 12,
                 "error": "boom no encoder"},
            ],
            "recommendation": {
                "recommended_model_id": "parakeet_ptbr_30s_int8",
                "recommended_threads": 4,
                "recommended_server_name": "local_parakeet_ptbr_30s",
                "needs_install": False,
                "reason": "três modelos medidos; PT-BR 30s venceu",
            },
        }
        instalados = {
            "qualcomm_parakeet_p", "tagarela_int8",
            "parakeet_ptbr_30s_int8",
        }
        with patch.object(panel, "installed_model_ids",
                          return_value=instalados):
            dlg._render_benchmark_result(resultado, None)
            self.assertEqual(str(dlg.apply_button.cget("state")), "normal")
            dlg.apply_button.invoke()
        valores = self._valores(dlg)
        self.assertEqual(len(valores), 6)
        textos = " ".join(" ".join(map(str, v)) for v in valores)
        self.assertIn("boom no encoder", textos)
        self.assertEqual(_recommendation_rows(dlg), [
            ("Local (Parakeet PT-BR 30s)", "4 threads"),
            ("Local (Qualcomm Parakeet) - CPU", "4 threads"),
            ("TAGARELA PT-BR", "2 threads"),
        ])
        self.assertNotIn("três modelos medidos", dlg.benchmark_var.get())
        # TODAS as linhas ideais destacadas: Qualcomm 4, TAGARELA 2,
        # PT-BR 30s 4 (o modelo vencedor não é o único destacado).
        destacados = [
            dlg.benchmark_results.item(iid, "values")
            for iid in dlg.benchmark_results.get_children()
            if "recommended" in dlg.benchmark_results.item(iid, "tags")
        ]
        self.assertEqual(
            sorted((str(v[0]), int(v[1])) for v in destacados),
            [("Local (Parakeet PT-BR 30s)", 4),
             ("Local (Qualcomm Parakeet) - CPU", 4),
             ("TAGARELA PT-BR", 2)],
        )
        # Ideal POR MODELO (folga de 10%): Qualcomm 4 (9,5×~10×), TAGARELA 2
        # (7,9×~8×), PT-BR 30s 4 — não só o vencedor.
        chamadas = [c.args for c in dlg.on_apply_recommendation.call_args_list]
        self.assertEqual(chamadas, [
            ("local_parakeet_ptbr_30s", 4),
            ("local_qualcomm_parakeet", 4),
            ("local_tagarela", 2),
        ])

    def test_aplicar_ignora_vencedor_invalido_e_grava_por_modelo(self):
        dlg = self.abrir(category="streaming")
        # Mesmo com o vencedor inválido (threads sem linha, needs_install,
        # servidor trocado), o Aplicar grava o ideal de cada modelo
        # INSTALADO e medido: 320 ms -> 2, 560 ms -> 4.
        variantes = []
        base = self._resultado_valido()
        sem_linha = self._resultado_valido()
        sem_linha["recommendation"] = {
            **base["recommendation"], "recommended_threads": 8}
        variantes.append(sem_linha)
        precisa_instalar = self._resultado_valido()
        precisa_instalar["recommendation"] = {
            **base["recommendation"], "needs_install": True}
        variantes.append(precisa_instalar)
        servidor_errado = self._resultado_valido()
        servidor_errado["recommendation"] = {
            **base["recommendation"],
            "recommended_server_name": "local_nemotron_320ms"}
        variantes.append(servidor_errado)
        esperado = [("local_nemotron_320ms", 2), ("local_nemotron_560ms", 4)]
        for resultado in variantes:
            with self.subTest(resultado=resultado["recommendation"]):
                dlg.on_apply_recommendation.reset_mock()
                instalados = {"nemotron_320ms_int8", "nemotron_560ms_int8"}
                with patch.object(panel, "installed_model_ids",
                                  return_value=instalados):
                    dlg._render_benchmark_result(resultado, None)
                    self.assertEqual(
                        str(dlg.apply_button.cget("state")), "normal")
                    dlg.apply_button.invoke()
                chamadas = [c.args for c in
                            dlg.on_apply_recommendation.call_args_list]
                self.assertEqual(chamadas, esperado)
        # Só o 320 instalado: só ele é aplicado, mesmo com o vencedor sendo
        # o 560 (válido no benchmark, mas desinstalado agora).
        dlg.on_apply_recommendation.reset_mock()
        with patch.object(panel, "installed_model_ids",
                          return_value={"nemotron_320ms_int8"}):
            dlg._render_benchmark_result(self._resultado_valido(), None)
            self.assertEqual(str(dlg.apply_button.cget("state")), "normal")
            dlg.apply_button.invoke()
        chamadas = [c.args for c in dlg.on_apply_recommendation.call_args_list]
        self.assertEqual(chamadas, [("local_nemotron_320ms", 2)])

    def test_sem_modelo_instalado_medido_nao_habilita_aplicar(self):
        dlg = self.abrir(category="streaming")
        with patch.object(panel, "installed_model_ids", return_value=set()):
            dlg._render_benchmark_result(self._resultado_valido(), None)
        self.assertEqual(str(dlg.apply_button.cget("state")), "disabled")
        dlg._apply_recommendation()
        dlg.on_apply_recommendation.assert_not_called()
        # A recusa não apaga a tabela (histórico persiste).
        self.assertEqual(len(self._valores(dlg)), 3)

    def test_somente_falhas_nao_gera_recomendacao(self):
        dlg = self.abrir(category="streaming")
        resultado = {
            "results": [],
            "failures": [{"model_id": "nemotron_320ms_int8",
                          "threads": 1, "error": "sem DLL"}],
            "recommendation": {
                "recommended_model_id": "nemotron_320ms_int8",
                "recommended_threads": 1,
                "recommended_server_name": "local_nemotron_320ms",
                "needs_install": False, "reason": "x"},
        }
        with patch.object(panel, "installed_model_ids",
                          return_value={"nemotron_320ms_int8"}):
            dlg._render_benchmark_result(resultado, None)
        self.assertEqual(len(self._valores(dlg)), 1)
        self.assertEqual(str(dlg.apply_button.cget("state")), "disabled")

    def test_instalar_ou_excluir_nao_apagam_a_tabela_nem_o_historico(self):
        """Install/delete PRESERVAM a tabela: só novo benchmark a substitui."""
        dlg = self.abrir(category="streaming")
        instalados = {"nemotron_320ms_int8", "nemotron_560ms_int8"}
        with patch.object(panel, "installed_model_ids",
                          return_value=instalados):
            dlg._render_benchmark_result(self._resultado_valido(), None)
        dlg._prepare_benchmark_bars(["nemotron_560ms_int8"])
        self.assertEqual(str(dlg.apply_button.cget("state")), "normal")
        with patch.object(dlg, "refresh", Mock()):
            dlg._install_done("nemotron_560ms_int8", None)
        self.assertEqual(len(self._valores(dlg)), 3)
        self.assertEqual(list(dlg._bench_bar_rows), ["nemotron_560ms_int8"])
        self.assertNotEqual(dlg.recommendation, {})
        self.assertEqual(str(dlg.apply_button.cget("state")), "normal")
        with patch.object(dlg, "refresh", Mock()):
            with patch.object(panel.messagebox, "showinfo"):
                dlg._delete_done("nemotron_560ms_int8", None, {})
        self.assertEqual(len(self._valores(dlg)), 3)
        self.assertEqual(list(dlg._bench_bar_rows), ["nemotron_560ms_int8"])
        self.assertNotEqual(dlg.recommendation, {})
        self.assertEqual(str(dlg.apply_button.cget("state")), "normal")


class ValidateRuntimeCbTest(BasePainelTest):
    def test_start_install_passa_validate_runtime_cb(self):
        import local_asr_engine
        sentinela = object()
        capturado = {}

        def falso_install(model_id, *, root_dir=None, validate_runtime_cb=None):
            capturado["cb"] = validate_runtime_cb
            capturado["model_id"] = model_id
            return Path(self.tmp.name)

        tinha = hasattr(local_asr_engine, "validate_installed_model_runtime")
        anterior = getattr(local_asr_engine, "validate_installed_model_runtime",
                           None)
        local_asr_engine.validate_installed_model_runtime = Mock(
            return_value=sentinela)
        try:
            dlg = self.abrir()
            with patch.object(panel, "install_model",
                              side_effect=falso_install):
                run = []

                class FioSync:
                    def __init__(self, *a, **k):
                        run.append((a, k))

                    def start(self):
                        run[0][1]["target"]()

                with patch.object(threading, "Thread", FioSync):
                    with patch.object(dlg, "_post_ui",
                                      side_effect=lambda fn: fn()):
                        with patch.object(dlg, "refresh", lambda: None):
                            dlg._start_install("qualcomm_parakeet_p")
            self.assertIn("cb", capturado)
            self.assertTrue(callable(capturado["cb"]))
            alvo = Path(self.tmp.name) / "alvo"
            self.assertIs(
                capturado["cb"]("qualcomm_parakeet_p", alvo), sentinela)
            local_asr_engine.validate_installed_model_runtime.assert_called_once()
            args, kwargs = (
                local_asr_engine.validate_installed_model_runtime.call_args)
            self.assertEqual(args[:2], ("qualcomm_parakeet_p", alvo))
        finally:
            if tinha:
                local_asr_engine.validate_installed_model_runtime = anterior
            else:
                delattr(local_asr_engine, "validate_installed_model_runtime")


class GcDiferidoTest(BasePainelTest):
    def test_delete_done_avisa_gc_diferido(self):
        dlg = self.abrir(category="streaming")
        dlg._jobs["nemotron_560ms_int8"] = {
            "kind": "delete", "cancel": threading.Event()}
        with patch.object(panel.messagebox, "showinfo") as info:
            with patch.object(panel.messagebox, "showerror"):
                dlg._delete_done(
                    "nemotron_560ms_int8", None,
                    {"freed_bytes": 10, "runtime_pending_restart": True})
            info.assert_called_once()
            texto = str(info.call_args.args[1])
            self.assertIn("Sherpa-ONNX", texto)
            self.assertIn("próxima abertura", texto)

    def test_delete_done_sem_gc_nao_avisa(self):
        dlg = self.abrir(category="streaming")
        dlg._jobs["nemotron_560ms_int8"] = {
            "kind": "delete", "cancel": threading.Event()}
        with patch.object(panel.messagebox, "showinfo") as info:
            with patch.object(panel.messagebox, "showerror"):
                dlg._delete_done(
                    "nemotron_560ms_int8", None,
                    {"freed_bytes": 10, "runtime_pending_restart": False})
            info.assert_not_called()


class CartaoN320Test(BasePainelTest):
    def test_streaming_exibe_cartao_do_nemotron_320ms(self):
        dlg = self.abrir(category="streaming")
        self.assertIn("nemotron_320ms_int8", dlg.cards)
        textos = _card_texts(dlg, "nemotron_320ms_int8")
        self.assertTrue(any(t.startswith("Em disco: 682 MB, RAM: 800 MB") for t in textos))
        # Descrição exata do Android no lugar de Prós/Contras.
        self.assertTrue(any(
            t == "Atualizações mais frequentes. Mais pesado."
            for t in textos))
        self.assertFalse(any(t.startswith("Prós:") for t in textos))
        self.assertFalse(any(t.startswith("Contras:") for t in textos))
        # Título no cabeçalho (label interna), não na borda do LabelFrame.
        self.assertEqual(str(dlg.cards["nemotron_320ms_int8"]["frame"]
                             .cget("text")), "")


class CartaoAcaoUnicaTest(BasePainelTest):
    """Paridade Android: um botão de ação à esquerda, Excluir à direita."""

    def test_botoes_nas_posicoes_do_android(self):
        dlg = self.abrir()
        # Estado "baixado": ação Instalar à esquerda e Excluir à direita.
        with patch.object(panel, "get_model_status",
                          return_value={"state": "downloaded",
                                        "partial_bytes": 0,
                                        "total_bytes": 100}):
            dlg.refresh()
        for model_id, w in dlg.cards.items():
            with self.subTest(modelo=model_id):
                acao = w["download"].grid_info()
                excluir = w["delete"].grid_info()
                self.assertEqual(acao["column"], 0)
                self.assertEqual(acao["sticky"], "w")
                self.assertEqual(excluir["column"], 1)
                self.assertEqual(excluir["sticky"], "e")
                # A coluna do meio cresce: Excluir fica colado à direita.
                self.assertEqual(
                    w["download"].master.columnconfigure(1).get("weight"), 1)
                self.assertEqual(str(w["delete"].cget("text")), "Excluir")

    def test_sem_dados_oculta_excluir_por_grid_remove(self):
        dlg = self.abrir()
        w = dlg.cards["tagarela_int8"]
        self.assertEqual(w["delete"].winfo_manager(), "")
        # Reaparecer restaura as opções (grid_remove preserva).
        with patch.object(panel, "get_model_status",
                          return_value={"state": "downloaded",
                                        "partial_bytes": 0,
                                        "total_bytes": 100}):
            dlg.refresh()
        self.assertEqual(w["delete"].grid_info()["column"], 1)
        self.assertEqual(w["delete"].grid_info()["sticky"], "e")

    def test_titulo_no_header_com_threads_a_direita(self):
        dlg = self.abrir()
        w = dlg.cards["tagarela_int8"]
        self.assertEqual(str(w["frame"].cget("text")), "")
        header = w["frame"].winfo_children()[0]
        titulo = header.winfo_children()[0]
        self.assertEqual(str(titulo.cget("text")), "TAGARELA PT-BR")
        botao_threads = dlg._thread_buttons["tagarela_int8"]
        self.assertIs(botao_threads.master, header)
        self.assertEqual(botao_threads.pack_info()["side"], "right")

    def test_sem_dados_mostra_baixar_e_sem_excluir(self):
        dlg = self.abrir()
        w = dlg.cards["tagarela_int8"]
        self.assertEqual(str(w["download"].cget("text")), "Baixar")
        self.assertEqual(str(w["download"].cget("state")), "normal")
        self.assertEqual(str(w["badge_var"].get()), "Não instalado")
        self.assertEqual(str(w["delete"].cget("state")), "disabled")

    def test_instalado_esconde_acao_e_mantem_excluir(self):
        dlg = self.abrir()
        with patch.object(panel, "get_model_status",
                          return_value={"state": "installed",
                                        "partial_bytes": 0,
                                        "total_bytes": 100}):
            dlg.refresh()
        w = dlg.cards["tagarela_int8"]
        self.assertEqual(str(w["download"].cget("text")), "Instalado")
        self.assertEqual(str(w["download"].cget("state")), "disabled")
        self.assertEqual(str(w["badge_var"].get()), "Instalado")
        self.assertEqual(str(w["delete"].cget("text")), "Excluir")
        self.assertEqual(str(w["delete"].cget("state")), "normal")

    def test_baixado_acao_vira_instalar_e_chama_start_install(self):
        dlg = self.abrir()
        with patch.object(panel, "get_model_status",
                          return_value={"state": "downloaded",
                                        "partial_bytes": 0,
                                        "total_bytes": 100}):
            dlg.refresh()
        w = dlg.cards["tagarela_int8"]
        self.assertEqual(str(w["download"].cget("text")), "Instalar")
        self.assertEqual(str(w["download"].cget("state")), "normal")
        self.assertEqual(str(w["badge_var"].get()),
                         "Baixado — toque em Instalar")
        self.assertEqual(str(w["delete"].cget("state")), "normal")
        with patch.object(dlg, "_start_install") as instalar:
            w["download"].invoke()
        instalar.assert_called_once_with("tagarela_int8")

    def test_parcial_mostra_retomar_falta_e_excluir(self):
        dlg = self.abrir()
        with patch.object(panel, "get_model_status",
                          return_value={"state": "not_downloaded",
                                        "partial_bytes": 100_000_000,
                                        "total_bytes": 670_576_784}):
            dlg.refresh()
        w = dlg.cards["tagarela_int8"]
        self.assertEqual(str(w["download"].cget("text")), "Retomar")
        self.assertEqual(str(w["download"].cget("state")), "normal")
        badge = str(w["badge_var"].get())
        self.assertTrue(badge.startswith("Pausado — falta "))
        self.assertIn("571 MB", badge)
        self.assertEqual(str(w["delete"].cget("state")), "normal")
        with patch.object(dlg, "_toggle_download") as retomar:
            w["download"].invoke()
        retomar.assert_called_once_with("tagarela_int8")

    def test_excluir_invoca_confirmacao(self):
        dlg = self.abrir()
        with patch.object(panel, "get_model_status",
                          return_value={"state": "installed",
                                        "partial_bytes": 0,
                                        "total_bytes": 100}):
            dlg.refresh()
        with patch.object(dlg, "_confirm_delete") as confirmar:
            dlg.cards["tagarela_int8"]["delete"].invoke()
        confirmar.assert_called_once_with("tagarela_int8")


class DeleteDuranteDownloadTest(BasePainelTest):
    """Excluir com download em curso: pausa e exclui o MESMO job (atomic)."""

    def test_confirm_delete_sem_job_avisa_sem_falar_de_pausa(self):
        dlg = self.abrir()
        with patch.object(panel.messagebox, "askyesno",
                          return_value=False) as pergunta:
            dlg._confirm_delete("tagarela_int8")
        texto = str(pergunta.call_args[0][1])
        self.assertTrue(texto.startswith("Excluir os arquivos de "))
        self.assertNotIn("pausado", texto)

    def test_confirm_delete_durante_download_marca_flag_e_pausa(self):
        dlg = self.abrir()
        job = {"kind": "download", "cancel": threading.Event(),
               "done": threading.Event()}
        dlg._jobs["tagarela_int8"] = job
        with patch.object(panel.messagebox, "askyesno",
                          return_value=True) as pergunta:
            with patch.object(panel, "delete_model_files") as apaga:
                dlg._confirm_delete("tagarela_int8")
                apaga.assert_not_called()
        texto = str(pergunta.call_args[0][1])
        self.assertIn("O download em curso será pausado.", texto)
        self.assertTrue(job["cancel"].is_set())
        self.assertTrue(job["delete_pending"])
        # O kind vira delete na confirmação: benchmark e novo delete ficam
        # bloqueados desde já e o fechamento do modal trata como delete.
        self.assertEqual(job["kind"], "delete")
        dlg._jobs.clear()

    def test_confirm_delete_durante_download_segundo_clique_nao_duplica(self):
        dlg = self.abrir()
        job = {"kind": "download", "cancel": threading.Event(),
               "delete_pending": True, "done": threading.Event()}
        dlg._jobs["tagarela_int8"] = job
        with patch.object(panel.messagebox, "askyesno",
                          return_value=True) as pergunta:
            dlg._confirm_delete("tagarela_int8")
        pergunta.assert_not_called()
        dlg._jobs.clear()

    def test_excluir_durante_download_worker_executa_delete_depois_da_pausa(self):
        dlg = self.abrir()
        entrou = threading.Event()
        libera = threading.Event()
        chamadas = []

        def download_pausavel(model_id, *, root_dir=None, cancel_event=None,
                              progress_cb=None):
            entrou.set()
            libera.wait(timeout=15)
            raise RuntimeError("cancelado")

        def delete_falso(model_id, *, root_dir=None):
            chamadas.append(model_id)
            return {"freed_bytes": 1}

        with patch.object(panel, "download_model", side_effect=download_pausavel), \
             patch.object(panel, "delete_model_files", side_effect=delete_falso):
            dlg._toggle_download("tagarela_int8")
            self.assertTrue(entrou.wait(timeout=10))
            with patch.object(panel.messagebox, "askyesno",
                              return_value=True):
                dlg._confirm_delete("tagarela_int8")
            libera.set()
            limite = time.monotonic() + 15
            while time.monotonic() < limite:
                self.root.update()
                if chamadas and "tagarela_int8" not in dlg._jobs:
                    break
                time.sleep(0.02)
            self.assertEqual(chamadas, ["tagarela_int8"])
            self.assertIsNone(panel._active_job("tagarela_int8"))
            self.assertNotIn("tagarela_int8", dlg._jobs)
            limite = time.monotonic() + 5
            while time.monotonic() < limite:
                self.root.update()
                texto = str(dlg.cards["tagarela_int8"]["badge_var"].get())
                if texto == "Não instalado":
                    break
                time.sleep(0.02)
            self.assertEqual(
                str(dlg.cards["tagarela_int8"]["badge_var"].get()),
                "Não instalado")

    def test_download_done_com_delete_pending_agenda_o_delete(self):
        dlg = self.abrir()
        job = {"kind": "download", "cancel": threading.Event(),
               "done": threading.Event(), "delete_pending": True}
        dlg._jobs["tagarela_int8"] = job
        chamadas = []

        def delete_falso(model_id, *, root_dir=None):
            chamadas.append(model_id)
            return {"freed_bytes": 1}

        # _download_done roda na UI thread: o _post_ui enfileira o início
        # do delete; executar a fila na hora prova o encadeamento. O worker
        # simulado não roda — o registro do job delete é a prova.
        with patch.object(dlg, "_post_ui", side_effect=lambda fn: fn()):
            with patch.object(panel, "delete_model_files",
                              side_effect=delete_falso):
                with patch.object(threading, "Thread") as fio:
                    fio.side_effect = lambda *a, **k: Mock(start=lambda: None)
                    dlg._download_done("tagarela_int8", None)
        self.assertEqual(dlg._jobs["tagarela_int8"]["kind"], "delete")
        dlg._jobs.clear()

    def test_confirm_delete_instalando_continua_bloqueado(self):
        dlg = self.abrir()
        dlg._jobs["tagarela_int8"] = {
            "kind": "install", "cancel": threading.Event()}
        with patch.object(panel.messagebox, "askyesno",
                          return_value=True) as pergunta:
            with patch.object(panel, "delete_model_files") as apaga:
                dlg._confirm_delete("tagarela_int8")
                apaga.assert_not_called()
        pergunta.assert_not_called()
        self.assertEqual(dlg._jobs["tagarela_int8"]["kind"], "install")
        dlg._jobs.clear()


class FormatoTamanhoTest(BasePainelTest):
    def test_card_qualcomm_em_mb(self):
        dlg = self.abrir()
        textos = _card_texts(dlg, "qualcomm_parakeet_p")
        linha = next(t for t in textos if t.startswith("Em disco:"))
        self.assertEqual(linha, "Em disco: 2.444 MB, RAM: 2.600 MB")
        self.assertNotIn("runtime Sherpa", linha)

    def test_card_tagarela_em_mb(self):
        dlg = self.abrir()
        linha = next(t for t in _card_texts(dlg, "tagarela_int8")
                     if t.startswith("Em disco:"))
        self.assertEqual(linha, "Em disco: 671 MB, RAM: 1.850 MB")

    def test_card_parakeet_v3_descricao_curta_sem_contras(self):
        dlg = self.abrir()
        textos = _card_texts(dlg, "parakeet_v3_int8")
        self.assertTrue(any(
            t == "Leve. Áudio inteiro, sem costura de janelas."
            for t in textos))
        self.assertFalse(any(t.startswith("Prós:") for t in textos))
        self.assertFalse(any(t.startswith("Contras:") for t in textos))
        linha = next(t for t in textos if t.startswith("Em disco:"))
        self.assertEqual(linha, "Em disco: 671 MB, RAM: 1.850 MB")

    def test_card_parakeet_ptbr_30s_sem_runtime_sherpa(self):
        dlg = self.abrir()
        linha = next(t for t in _card_texts(dlg, "parakeet_ptbr_30s_int8")
                     if t.startswith("Em disco:"))
        self.assertEqual(linha, "Em disco: 673 MB, RAM: 850 MB")
        textos = _card_texts(dlg, "parakeet_ptbr_30s_int8")
        # Descrição exata do Android, no lugar de Prós/Contras.
        self.assertTrue(any(
            t == "Ajustado para pt-BR. Full CPU (ONNX Runtime)."
            for t in textos))
        self.assertFalse(any(t.startswith("Prós:") for t in textos))
        self.assertFalse(any(t.startswith("Contras:") for t in textos))

    def test_card_streaming_em_mb(self):
        dlg = self.abrir(category="streaming")
        linha = next(t for t in _card_texts(dlg, "nemotron_560ms_int8")
                     if t.startswith("Em disco:"))
        self.assertEqual(linha, "Em disco: 682 MB, RAM: 800 MB")


class BenchmarkHistoricoTest(BasePainelTest):
    """Histórico persistente do benchmark (local_asr_benchmark_history)."""

    def _resultado(self):
        return {
            "category": "streaming",
            "hardware": self._hardware(),
            "results": [
                {"model_id": "nemotron_320ms_int8", "threads": 2,
                 "speed_x": 1.8, "rtf": 0.556,
                 "chunk_p95_ms": 230, "pct_on_time": 100.0},
                {"model_id": "nemotron_560ms_int8", "threads": 4,
                 "speed_x": 3.1, "rtf": 0.323,
                 "chunk_p95_ms": 190, "pct_on_time": 100.0},
            ],
            "failures": [
                {"model_id": "nemotron_560ms_int8", "threads": 6,
                 "error": "boom no carregamento"},
            ],
            "recommendation": {
                "recommended_model_id": "nemotron_560ms_int8",
                "recommended_threads": 4,
                "recommended_server_name": "local_nemotron_560ms",
                "needs_install": False,
                "reason": "medido neste PC",
            },
        }

    def _hardware(self):
        return hist.current_benchmark_hardware()

    def _valores(self, dlg):
        return [
            dlg.benchmark_results.item(iid, "values")
            for iid in dlg.benchmark_results.get_children()
        ]

    def _esperar(self, condicao, timeout=15.0):
        limite = time.monotonic() + timeout
        while time.monotonic() < limite:
            self.root.update()
            try:
                if condicao():
                    return True
            except tk.TclError:
                pass
            time.sleep(0.02)
        return False

    def test_reabrir_restaura_ultimo_benchmark_da_categoria(self):
        hist.record_benchmark_result(
            "streaming", self._resultado(), hardware=self._hardware(),
            elapsed_seconds=75.0, root_dir=self.root_dir)
        instalados = {"nemotron_320ms_int8", "nemotron_560ms_int8"}
        with patch.object(panel, "installed_model_ids",
                          return_value=instalados):
            dlg = self.abrir(category="streaming")
        self.assertEqual(len(self._valores(dlg)), 3)
        textos = " ".join(" ".join(map(str, v)) for v in self._valores(dlg))
        self.assertIn("boom no carregamento", textos)
        self.assertIn("Último benchmark executado em",
                      dlg.benchmark_var.get())
        self.assertTrue(_recommendation_rows(dlg))
        self.assertEqual(dlg.benchmark_status_var.get(),
                         "Decorrido 01:15 · concluído")
        self.assertEqual(str(dlg.apply_button.cget("state")), "normal")
        # Isolamento por categoria: a outra tabela começa vazia.
        outro = self.abrir(category="offline")
        self.assertEqual(outro.benchmark_results.get_children(), ())
        self.assertNotIn("Último benchmark", outro.benchmark_var.get())

    def test_modelo_removido_do_catalogo_ainda_aparece_no_historico(self):
        hist.record_benchmark_result(
            "streaming", self._resultado(), hardware=self._hardware(),
            root_dir=self.root_dir)
        catalogo = {mid: entry for mid, entry in panel.LOCAL_ASR_CATALOG.items()
                    if mid != "nemotron_560ms_int8"}
        with patch.object(panel, "LOCAL_ASR_CATALOG", catalogo):
            dlg = self.abrir(category="streaming")
        self.assertEqual(len(self._valores(dlg)), 3)
        self.assertEqual(self._valores(dlg)[1][0], "nemotron_560ms_int8")
        self.assertEqual(str(dlg.apply_button.cget("state")), "disabled")

    def test_hardware_diferente_mostra_tabela_com_aplicar_bloqueado(self):
        hardware = dict(self._hardware(),
                        physical_cores=self._hardware()[
                            "physical_cores"] + 2)
        hist.record_benchmark_result(
            "streaming", self._resultado(), hardware=hardware,
            elapsed_seconds=10.0, root_dir=self.root_dir)
        instalados = {"nemotron_320ms_int8", "nemotron_560ms_int8"}
        with patch.object(panel, "installed_model_ids",
                          return_value=instalados):
            dlg = self.abrir(category="streaming")
        # A tabela do histórico é SEMPRE restaurada (nada some por hardware).
        self.assertEqual(len(self._valores(dlg)), 3)
        self.assertIn("Último benchmark executado em",
                      dlg.benchmark_var.get())
        self.assertIn("hardware deste PC mudou", dlg.benchmark_var.get())
        self.assertEqual(str(dlg.apply_button.cget("state")), "disabled")
        self.assertEqual(dlg.recommendation, {})

    def test_erro_e_cancelamento_nao_apagam_a_tabela(self):
        dlg = self.abrir(category="streaming")
        instalados = {"nemotron_320ms_int8", "nemotron_560ms_int8"}
        with patch.object(panel, "installed_model_ids",
                          return_value=instalados):
            dlg._render_benchmark_result(self._resultado(), None)
        self.assertEqual(len(self._valores(dlg)), 3)
        dlg._benchmark_elapsed_seconds = 42.0
        dlg._render_benchmark_result(None, None)  # cancelado
        self.assertEqual(len(self._valores(dlg)), 3)
        self.assertIn("Benchmark cancelado.", dlg.benchmark_var.get())
        self.assertEqual(dlg.benchmark_status_var.get(),
                         "Decorrido 00:42 · cancelado")
        dlg._render_benchmark_result(None, "DLL ausente")
        self.assertEqual(len(self._valores(dlg)), 3)
        self.assertIn("Falha no benchmark: DLL ausente",
                      dlg.benchmark_var.get())
        self.assertEqual(dlg.benchmark_status_var.get(),
                         "Decorrido 00:42 · falhou")
        self.assertEqual(str(dlg.benchmark_button.cget("state")), "normal")

    def test_worker_grava_historico_mesmo_com_janela_fechada(self):
        libera = threading.Event()
        resultado = self._resultado()

        def falso_audio(**kwargs):
            alvo = Path(self.tmp.name) / "bench.wav"
            alvo.write_bytes(b"\x00" * 44)
            return alvo

        def falso_run(*args, **kwargs):
            libera.wait(10)
            return resultado

        dlg = self.abrir(category="streaming")
        with patch.object(panel, "ensure_benchmark_audio",
                          side_effect=falso_audio):
            with patch.object(panel, "run_local_asr_benchmark",
                              side_effect=falso_run):
                dlg._start_benchmark()
                info = panel._active_benchmark(dlg._bench_key)
                self.assertIsNotNone(info)
                # Fecha a janela SEM cancelar: o worker continua e grava.
                dlg._destroyed = True
                libera.set()
                self.assertTrue(info["done"].wait(timeout=10))
        registro = hist.load_benchmark_history(
            self.root_dir)["categories"]["streaming"]
        self.assertEqual([r["model_id"] for r in registro["results"]],
                         ["nemotron_320ms_int8", "nemotron_560ms_int8"])
        # Reabrir restaura o que o worker gravou.
        dlg2 = self.abrir(category="streaming")
        self.assertEqual(len(self._valores(dlg2)), 3)
        self.assertIn("Último benchmark executado em",
                      dlg2.benchmark_var.get())

    def test_apenas_inicio_real_substitui_a_tabela(self):
        libera = threading.Event()
        resultado = self._resultado()

        def falso_audio(**kwargs):
            alvo = Path(self.tmp.name) / "bench.wav"
            alvo.write_bytes(b"\x00" * 44)
            return alvo

        def falso_run(*args, **kwargs):
            libera.wait(10)
            return resultado

        dlg = self.abrir(category="streaming")
        instalados = {"nemotron_320ms_int8", "nemotron_560ms_int8"}
        with patch.object(panel, "installed_model_ids",
                          return_value=instalados):
            dlg._render_benchmark_result(self._resultado(), None)
            self.assertEqual(len(self._valores(dlg)), 3)
            with patch.object(panel, "ensure_benchmark_audio",
                              side_effect=falso_audio):
                with patch.object(panel, "run_local_asr_benchmark",
                                  side_effect=falso_run):
                    dlg._start_benchmark()
                    # O início real limpou a tabela e preparou o progresso.
                    self.assertEqual(dlg.benchmark_results.get_children(), ())
                    self.assertEqual(dlg.benchmark_status_var.get(),
                                     "Decorrido 00:00 · preparando")
                    info = panel._active_benchmark(dlg._bench_key)
                    self.assertIsNotNone(info)
                    libera.set()
                    self.assertTrue(info["done"].wait(timeout=10))
                # Concluído: a tabela volta preenchida com o resultado novo.
                self.assertTrue(self._esperar(
                    lambda: len(self._valores(dlg)) == 3
                    and _recommendation_rows(dlg)))
                self.assertNotEqual(dlg.recommendation, {})
                self.assertEqual(str(dlg.apply_button.cget("state")),
                                 "normal")


if __name__ == "__main__":
    unittest.main()
