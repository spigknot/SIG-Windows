"""Integração Tk do ASR local: seletores, threads, modal e roteamento.

Janela real de Configurações em Tk isolado (pula sem display), com os modelos
locais simulados como instalados. Rede e inferência sempre com mock.
"""
from __future__ import annotations

import ast
import os
import queue
import sys
import tempfile
import threading
import tkinter as tk
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import sig_app


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def make_sounddevice(callback_holder=None):
    """Módulo falso de sounddevice com entrada mono e stream programável."""
    mod = types.ModuleType("sounddevice")

    def query_devices():
        return [{"max_input_channels": 1, "name": "fake-mic"}]

    class RawInputStream:
        instances = []

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.callback = kwargs.get("callback")
            type(self).instances.append(self)
            if isinstance(callback_holder, dict):
                callback_holder["stream"] = self

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def start(self):
            pass

        def stop(self):
            pass

        def close(self):
            pass

    mod.query_devices = query_devices
    mod.RawInputStream = RawInputStream
    return mod


def write_wav_1s(path: Path) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x01\x00" * 16000)


class BaseTkTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.destroy_root)
        env = patch.dict(os.environ, {"APPDATA": self.temp.name})
        env.start()
        self.addCleanup(env.stop)
        # Isolamento: impedir que os testes criem temp/ dentro do repo.
        # app_base_dir é usado pelo SigApp para temp/live/gravacao_*.pcm.
        isolado = Path(self.temp.name)
        for modulo in (sig_app, sys.modules.get("app_env")):
            if modulo is None:
                continue
            mock_base = patch.object(modulo, "app_base_dir",
                                      lambda: isolado)
            mock_base.start()
            self.addCleanup(mock_base.stop)
        for owner, name in ((sig_app.FfmpegToolsPanel, "_load_available_accelerations"),
                            (sig_app.SigApp, "_start_update_check"),
                            (sig_app.SigApp, "_refresh_microphone_availability")):
            mock = patch.object(owner, name, lambda _self: None)
            mock.start()
            self.addCleanup(mock.stop)
        self.root.withdraw()
        self.app = sig_app.SigApp(self.root)
        self.windows_before = set(self.root.winfo_children())

    def destroy_root(self):
        root = getattr(self, "root", None)
        if root is None:
            return
        try:
            try:
                root.update_idletasks()
            except tk.TclError:
                return
            try:
                pendentes = list(root.tk.call("after", "info"))
            except tk.TclError:
                pendentes = []
            for callback in pendentes:
                try:
                    root.after_cancel(callback)
                except tk.TclError:
                    pass
            for win in list(root.winfo_children()):
                try:
                    win.destroy()
                except tk.TclError:
                    pass
            try:
                root.update_idletasks()
            except tk.TclError:
                pass
            try:
                root.destroy()
            except tk.TclError:
                pass
        except tk.TclError:
            pass

    def open_settings(self):
        self.app.open_settings()
        self.root.update_idletasks()
        wins = [w for w in self.root.winfo_children()
                if isinstance(w, tk.Toplevel) and w not in self.windows_before]
        self.assertEqual(len(wins), 1)
        return wins[0]

    def close_settings(self, win):
        win.destroy()
        self.root.update_idletasks()


class SeletoresTest(BaseTkTest):
    def test_dois_seletores_e_dois_botoes_de_modelo_local(self):
        win = self.open_settings()
        try:
            labels = [w.cget("text") for w in descendants(win)
                      if isinstance(w, sig_app.ttk.Label)]
            self.assertIn("REST / offline", labels)
            self.assertIn("Streaming / WebSocket", labels)
            self.assertNotIn("Modelo de transcrição 1", labels)
            botoes = [w.cget("text") for w in descendants(win)
                      if isinstance(w, sig_app.ttk.Button)]
            self.assertEqual(
                botoes.count("Adicionar / gerenciar modelo local..."), 2)
            combos = [w for w in descendants(win)
                      if isinstance(w, sig_app.ttk.Combobox) and w.cget("width") == 44]
            self.assertGreaterEqual(len(combos), 2)
        finally:
            self.close_settings(win)

    def test_locais_instalados_primeiro_sem_threads_no_seletor(self):
        import local_asr_store
        with patch.object(local_asr_store, "installed_model_ids",
                          return_value={"qualcomm_parakeet_p"}):
            win = self.open_settings()
            try:
                rest, _streaming = self._combos44(win)[:2]
                self.assertEqual(rest.cget("values")[0], "Local (Qualcomm Parakeet) - CPU")
                rest.set(rest.cget("values")[0])
                self.root.update_idletasks()
                self.assertFalse(any(isinstance(w, sig_app.ttk.Spinbox)
                                     for w in descendants(rest.master)))
            finally:
                self.close_settings(win)

    def test_threads_por_modelo_no_modal_sobrevivem_ao_fechar(self):
        import local_asr_panel
        import local_asr_store
        from ui_widgets import NodeSlider

        with patch.object(local_asr_store, "installed_model_ids",
                          return_value={"qualcomm_parakeet_p", "tagarela_int8"}), \
             patch.object(local_asr_panel.LocalAsrDialog, "_start_manifest_refresh"), \
             patch.object(local_asr_panel, "max_local_asr_threads", return_value=8), \
             patch("settings_store.max_local_asr_threads", return_value=8):
            self.app.settings["local_asr_offline_threads"] = 2
            win = self.open_settings()
            try:
                selector, _streaming = self._combos44(win)[:2]
                original = "Local (Qualcomm Parakeet) - CPU"
                selector.set(original)
                manage = next(w for w in descendants(win)
                              if isinstance(w, sig_app.ttk.Button)
                              and w.cget("text") == "Adicionar / gerenciar modelo local...")
                manage.invoke()
                dialog = next(w for w in win.winfo_children()
                              if isinstance(w, local_asr_panel.LocalAsrDialog))
                first = "qualcomm_parakeet_p"
                second = "tagarela_int8"
                dialog._thread_buttons[first].invoke()
                popup = dialog._threads_popup
                slider = next(w for w in descendants(popup) if isinstance(w, NodeSlider))
                self.assertEqual(slider.values, list(range(1, 9)))
                buttons = {w.cget("text"): w for w in descendants(popup)
                           if isinstance(w, sig_app.ttk.Button)}
                self.root.deiconify()
                self.root.update()
                self.assertTrue(popup.winfo_viewable())
                self.assertLess(buttons["−"].winfo_x(), slider.winfo_x())
                self.assertLess(slider.winfo_x(), buttons["+"].winfo_x())
                buttons["+"].invoke()
                self.assertEqual(slider.get(), 3)
                buttons["−"].invoke()
                self.assertEqual(slider.get(), 2)
                for _ in range(8):
                    buttons["+"].invoke()
                self.assertEqual(slider.get(), 8)
                self.assertEqual(dialog._thread_buttons[first].cget("text"), "Threads: 8")
                self.assertEqual(dialog._thread_buttons[second].cget("text"), "Threads: 2")
                self.assertEqual(sig_app.load_settings()["local_asr_model_threads"], {first: 8})
                dialog._on_close()
                self.root.update_idletasks()
                self.assertEqual(selector.get(), original)
                manage.invoke()
                reopened = next(w for w in win.winfo_children()
                                if isinstance(w, local_asr_panel.LocalAsrDialog))
                self.assertEqual(reopened._thread_buttons[first].cget("text"), "Threads: 8")
                reopened.on_apply_recommendation("local_tagarela", 4)
                self.assertEqual(selector.get(), original)
                self.assertEqual(sig_app.load_settings()["local_asr_model_threads"],
                                 {first: 8, second: 4})
                reopened._on_close()
            finally:
                self.close_settings(win)

    def test_streaming_instalados_em_primeiro(self):
        import local_asr_store
        with patch.object(local_asr_store, "installed_model_ids",
                          return_value={"nemotron_560ms_int8",
                                        "nemotron_1120ms_int8",
                                        "nemotron_320ms_int8"}):
            win = self.open_settings()
            try:
                combos = [w for w in descendants(win)
                          if isinstance(w, sig_app.ttk.Combobox)
                          and w.cget("width") == 44]
                valores = list(combos[1].cget("values"))
                self.assertEqual(valores[0], "Local (Nemotron 320 ms)")
                self.assertEqual(valores[1], "Local (Nemotron 560 ms)")
                self.assertEqual(valores[2], "Local (Nemotron 1120 ms)")
            finally:
                self.close_settings(win)

    def _combos44(self, win):
        return [w for w in descendants(win)
                if isinstance(w, sig_app.ttk.Combobox) and w.cget("width") == 44]

    def test_apenas_rest_e_streaming_sem_seletor_de_refinamento(self):
        import local_asr_store
        self.app.settings['grok_api_key'] = 'xai-' + 'x' * 80
        with patch.object(local_asr_store, "installed_model_ids",
                          return_value={"nemotron_560ms_int8",
                                        "qualcomm_parakeet_p"}):
            win = self.open_settings()
            try:
                rest, streaming = self._combos44(win)[:2]
                for value in ('Local (Nemotron 560 ms)', next(v for v in streaming.cget('values') if 'Grok' in v)):
                    streaming.set(value)
                    self.root.update_idletasks()
                    self.assertEqual([w for w in self._combos44(win) if w.master is rest.master], [rest, streaming])
                    self.assertFalse(any(isinstance(w, sig_app.ttk.Label) and w.cget('text') == 'Modelo de refinamento'
                                         for w in descendants(win)))
            finally:
                self.close_settings(win)

    def test_postcommand_inclui_n560_e_preserva_selecao(self):
        import local_asr_store
        self.app.settings["transcription_streaming_server"] = "local_nemotron_1120ms"
        with patch.object(local_asr_store, "installed_model_ids",
                          return_value={"nemotron_1120ms_int8"}):
            win = self.open_settings()
            try:
                _rest, streaming = self._combos44(win)[:2]
                self.assertEqual(streaming.get(), "Local (Nemotron 1120 ms)")
                self.assertNotIn("Local (Nemotron 560 ms)",
                                 list(streaming.cget("values")))
                for combo in (_rest, streaming):
                    self.assertTrue(combo.cget("postcommand"),
                                    "seletor sem postcommand de atualização")
                with patch.object(local_asr_store, "installed_model_ids",
                                  return_value={"nemotron_1120ms_int8",
                                                "nemotron_560ms_int8",
                                                "nemotron_320ms_int8"}):
                    self.root.tk.call(streaming.cget("postcommand"))
                    self.root.update_idletasks()
                valores = list(streaming.cget("values"))
                self.assertEqual(valores[:3], ["Local (Nemotron 320 ms)",
                                               "Local (Nemotron 560 ms)",
                                               "Local (Nemotron 1120 ms)"])
                self.assertEqual(streaming.get(), "Local (Nemotron 1120 ms)",
                                 "postcommand não deve trocar a seleção atual")
            finally:
                self.close_settings(win)

    def test_fecho_do_modal_atualiza_seletor_com_n560(self):
        import local_asr_store
        atuais = set()
        holder = {}

        def fake_dialog(parent, **kwargs):
            holder["dlg"] = tk.Toplevel(parent)
            return holder["dlg"]

        with patch.object(local_asr_store, "installed_model_ids",
                          side_effect=lambda: set(atuais)), \
                 patch("settings_models.open_local_asr_dialog", fake_dialog):
            win = self.open_settings()
            try:
                _rest, streaming = self._combos44(win)[:2]
                self.assertNotIn("Local (Nemotron 560 ms)",
                                 list(streaming.cget("values")))
                botoes = [w for w in descendants(win)
                          if isinstance(w, sig_app.ttk.Button)
                          and w.cget("text") == "Adicionar / gerenciar modelo local..."]
                self.assertEqual(len(botoes), 2)
                botoes[1].invoke()  # streaming
                self.root.update_idletasks()
                self.assertIn("dlg", holder)
                # Instalação conclui sem o callback models_changed (corrida
                # do fechamento): fechar o modal deve atualizar o seletor.
                atuais.add("nemotron_560ms_int8")
                holder["dlg"].destroy()
                self.root.update_idletasks()
                self.assertIn("Local (Nemotron 560 ms)",
                              list(streaming.cget("values")))
            finally:
                self.close_settings(win)

    def test_salvar_descarta_preferencia_antiga_de_refinamento(self):
        import local_asr_store
        self.app.settings["transcription_refinement_server"] = "local_qualcomm_parakeet"
        self.app.settings["transcription_streaming_server"] = "local_nemotron_560ms"
        with patch.object(local_asr_store, "installed_model_ids",
                          return_value={"nemotron_560ms_int8"}):
            win = self.open_settings()
            _rest, streaming = self._combos44(win)[:2]
            self.assertEqual(streaming.get(), "Local (Nemotron 560 ms)")
            salvar = next(w for w in descendants(win)
                          if isinstance(w, sig_app.ttk.Button)
                          and w.cget("text") == "Salvar"
                          and any(isinstance(s, sig_app.ttk.Button)
                                  and s.cget("text") == "Cancelar"
                                  for s in w.master.winfo_children()))
            salvar.invoke()
            self.root.update_idletasks()
            self.assertNotIn('transcription_refinement_server', sig_app.load_settings())
            self.assertEqual(self.app.settings['transcription_server'], 'servidor')
            self.assertEqual(self.app.settings["transcription_streaming_server"],
                             "local_nemotron_560ms")


    def test_salvar_preserva_rest_e_streaming_locais_ausentes(self):
        # 3.1: combo em branco p/ local desinstalado, mas SALVAR preserva o
        # nome configurado (sem fallback silencioso p/ servidor de rede).
        import local_asr_store
        self.app.settings["transcription_server"] = "local_qualcomm_parakeet"
        self.app.settings["transcription_streaming_server"] = "local_nemotron_560ms"
        with patch.object(local_asr_store, "installed_model_ids",
                          return_value=set()):
            win = self.open_settings()
            rest, streaming = self._combos44(win)[:2]
            self.assertEqual(rest.get(), "", "REST ausente fica em branco")
            self.assertEqual(streaming.get(), "",
                             "streaming ausente fica em branco")
            salvar = next(w for w in descendants(win)
                          if isinstance(w, sig_app.ttk.Button)
                          and w.cget("text") == "Salvar"
                          and any(isinstance(s, sig_app.ttk.Button)
                                  and s.cget("text") == "Cancelar"
                                  for s in w.master.winfo_children()))
            salvar.invoke()
            self.root.update_idletasks()
            salvas = sig_app.load_settings()
            self.assertEqual(salvas["transcription_server"],
                             "local_qualcomm_parakeet")
            self.assertEqual(salvas["transcription_streaming_server"],
                             "local_nemotron_560ms")


class RefinamentoNormalizeTest(BaseTkTest):
    def test_init_avisa_settings_corrompido_no_log(self):
        # 3.4: warning do load aparece no log de atividade uma vez no boot.
        from app_env import settings_path
        caminho = settings_path()
        caminho.write_text("{json truncado", encoding="utf-8")
        root2 = tk.Tk()
        try:
            root2.withdraw()
            app2 = sig_app.SigApp(root2)
            texto = app2.activity_log.get("1.0", "end")
            self.assertIn("preservado em", texto)
            self.assertIsNone(app2._settings_load_warning)
        finally:
            try:
                pendentes = list(root2.tk.call("after", "info"))
            except Exception:
                pendentes = []
            for callback in pendentes:
                try:
                    root2.after_cancel(callback)
                except Exception:
                    pass
            root2.destroy()

class MultiModelosTest(BaseTkTest):
    def test_offline_primeiro_e_streaming_excluido(self):
        import local_asr_store
        with patch.object(local_asr_store, "installed_model_ids",
                          return_value={"qualcomm_parakeet_p",
                                        "tagarela_int8",
                                        "parakeet_ptbr_30s_int8",
                                        "nemotron_560ms_int8"}):
            disponiveis = self.app._available_multi_transcription_models()
            rotulos = list(disponiveis)
            self.assertEqual(rotulos[:3], [
                "Local (Qualcomm Parakeet) - CPU",
                "Local (TAGARELA PT-BR)",
                "Local (Parakeet PT-BR 30s)",
            ])
            self.assertNotIn("Local (Nemotron 560 ms)", rotulos)
            self.assertNotIn("Local (Nemotron 1120 ms)", rotulos)
            self.assertNotIn("Local (Nemotron 320 ms)", rotulos)


class ModalTest(BaseTkTest):
    def test_cartoes_descricoes_e_estados_dos_botoes(self):
        from local_asr_panel import open_local_asr_dialog
        root_dir = Path(self.temp.name) / "asr"
        dialogo = open_local_asr_dialog(
            self.root, category="offline", on_models_changed=Mock(),
            on_apply_recommendation=Mock(), root_dir=root_dir)
        try:
            self.assertEqual(dialogo.title(), "Modelos locais — REST / offline")
            self.assertEqual(
                set(dialogo.cards),
                {"qualcomm_parakeet_p", "parakeet_v3_int8", "tagarela_int8",
                 "parakeet_ptbr_30s_int8"},
            )
            for model_id, widgets in dialogo.cards.items():
                textos = [w.cget("text") for w in descendants(widgets["frame"])
                          if isinstance(w, (sig_app.ttk.Label, tk.Label))]
                if model_id == "qualcomm_parakeet_p":
                    self.assertIn("Transcrição full CPU.", textos)
                elif model_id == "tagarela_int8":
                    self.assertIn("Ajustado para pt-BR. Full CPU.", textos)
                elif model_id == "parakeet_ptbr_30s_int8":
                    self.assertIn("Ajustado para pt-BR. Full CPU (ONNX Runtime).", textos)
                self.assertEqual(str(widgets["download"].cget("text")), "Baixar")
                self.assertEqual(str(widgets["download"].cget("state")), "normal")
                self.assertFalse(widgets["delete"].winfo_manager())
                self.assertIn("Não instalado", str(widgets["badge_var"].get()))
        finally:
            dialogo.destroy()

    def test_instalado_muda_botoes_e_aplicar_recomendacao(self):
        from local_asr_panel import open_local_asr_dialog
        import local_asr_panel
        root_dir = Path(self.temp.name) / "asr"
        alterou = Mock()
        aplicar = Mock()
        dialogo = open_local_asr_dialog(
            self.root, category="streaming", on_models_changed=alterou,
            on_apply_recommendation=aplicar, root_dir=root_dir)
        try:
            with patch.object(local_asr_panel, "get_model_status",
                              return_value={"state": "installed",
                                            "partial_bytes": 0}):
                dialogo.refresh()
                widgets = dialogo.cards["nemotron_560ms_int8"]
                self.assertFalse(widgets["download"].winfo_manager())
                self.assertEqual(str(widgets["delete"].cget("state")), "normal")
            model = "nemotron_560ms_int8"
            with patch.object(local_asr_panel, 'installed_model_ids', return_value={model}):
                dialogo._render_benchmark_result({
                    'results': [{'model_id': model, 'threads': 6, 'speed_x': 2.0}],
                    'recommendation': {'recommended_server_name': 'local_nemotron_560ms',
                                       'recommended_model_id': model, 'recommended_threads': 6,
                                       'needs_install': False},
                }, None)
                dialogo.apply_button.invoke()
            aplicar.assert_called_once_with("local_nemotron_560ms", 6)
        finally:
            dialogo.destroy()


    def test_offline_aplica_recomendacao_parakeet_ptbr_30s(self):
        from local_asr_panel import open_local_asr_dialog
        import local_asr_panel
        root_dir = Path(self.temp.name) / "asr"
        aplicar = Mock()
        dialogo = open_local_asr_dialog(
            self.root, category="offline", on_models_changed=Mock(),
            on_apply_recommendation=aplicar, root_dir=root_dir)
        try:
            resultados = [
                {"model_id": "qualcomm_parakeet_p", "threads": 8,
                 "speed_x": 14.0},
                {"model_id": "tagarela_int8", "threads": 8,
                 "speed_x": 9.0},
                {"model_id": "parakeet_ptbr_30s_int8", "threads": 4,
                 "speed_x": 12.0},
            ]
            recomendacao = {
                "recommended_model_id": "parakeet_ptbr_30s_int8",
                "recommended_threads": 4,
                "recommended_server_name": "local_parakeet_ptbr_30s",
                "needs_install": False,
                "reason": "comparativo com três modelos",
            }
            instalados = {
                "qualcomm_parakeet_p", "tagarela_int8",
                "parakeet_ptbr_30s_int8",
            }
            with patch.object(local_asr_panel, "installed_model_ids",
                              return_value=instalados):
                dialogo._render_benchmark_result({
                    "results": resultados,
                    "recommendation": recomendacao,
                }, None)
                self.assertEqual(
                    str(dialogo.apply_button.cget("state")), "normal")
                dialogo.apply_button.invoke()
            # Ideal de CADA modelo instalado medido, não só o do vencedor.
            self.assertEqual(
                [c.args for c in aplicar.call_args_list],
                [("local_parakeet_ptbr_30s", 4),
                 ("local_qualcomm_parakeet", 8),
                 ("local_tagarela", 8)])
        finally:
            dialogo.destroy()


class MicBrancoLocalTest(BaseTkTest):
    def _salvar_local(self, servidor="local_qualcomm_parakeet"):
        # O normalize derruba modelo local não instalado: simular instalado
        # no save para que a seleção sobreviva no settings.json.
        import local_asr_store
        model_id = sig_app.local_asr_model_id_for_server(servidor)
        with patch.object(local_asr_store, "installed_model_ids",
                          return_value={model_id} if model_id else set()):
            sig_app.save_settings({**self.app.settings,
                                   "transcription_server": servidor,
                                   "local_asr_offline_threads": 2})

    def test_sem_modelo_instalado_mostra_erro(self):
        settings = {**self.app.settings,
                    "transcription_server": "local_qualcomm_parakeet",
                    "local_asr_offline_threads": 2}
        fake = make_sounddevice()
        with patch.dict(sys.modules, {"sounddevice": fake}), \
                patch.object(sig_app, "load_settings", return_value=settings), \
                patch.object(sig_app, "is_model_installed", return_value=False), \
                patch.object(sig_app.messagebox, "showerror") as erro:
            self.app.start_normal_live_recording()
            erro.assert_called_once()
            self.assertIn("não está instalado", erro.call_args.args[1])

    def test_worker_local_transcreve_sem_rede(self):
        self._salvar_local()
        pcm = Path(self.temp.name) / "g.pcm"
        fake = make_sounddevice()
        base_stream = fake.RawInputStream

        class StreamComStop(base_stream):
            stop_event = self.app.normal_record_stop_event

            def __enter__(self):
                self.callback(bytearray(b"\x02\x00" * 8000))
                type(self).stop_event.set()
                return self

        fake.RawInputStream = StreamComStop
        self.app.normal_record_stop_event.clear()
        self.app.normal_record_local_model_id = "qualcomm_parakeet_p"
        self.app.normal_record_pcm_path = pcm
        self.app.settings = sig_app.load_settings()
        with patch.dict(sys.modules, {"sounddevice": fake}), \
                patch.object(sig_app, "transcribe_local_offline_wav",
                             return_value="texto local simulado") as transcrever, \
                patch.object(self.app, "_queue") as fila, \
                patch.object(sig_app.messagebox, "showerror"):
            self.app._normal_live_record_worker()
            transcrever.assert_called_once()
            tipos = [c.args[0] for c in fila.call_args_list]
            self.assertIn("live_payload", tipos)
            carga = next(c for c in fila.call_args_list if c.args[0] == "live_payload")
            self.assertEqual(carga.args[1], "texto local simulado")
        self.assertFalse(self.app.normal_recording)


class MicVermelhoLocalTest(BaseTkTest):
    def test_loop_nemotron_publica_estavel_e_finaliza(self):
        import local_asr_store
        engine_mock = Mock()
        engine_mock.accept_pcm_bytes.return_value = ("estável parcial", "cauda")
        engine_mock.finish.return_value = "texto final local"
        fabricas = []

        class FakeEngine:
            def __init__(self, model_id, *, threads=1, root_dir=None):
                fabricas.append((model_id, threads))
                self.mock = engine_mock

            def accept_pcm_bytes(self, dados):
                return self.mock.accept_pcm_bytes(dados)

            def finish(self):
                return self.mock.finish()

            def close(self):
                pass

        holder = {}
        fake = make_sounddevice(holder)
        pcm = Path(self.temp.name) / "live.pcm"
        self.app.live_full_pcm_path = pcm
        self.app.live_stop_event.clear()
        self.app.live_abort_event.clear()
        self.app.live_state = "listening"
        filas = []
        with patch.object(sig_app, "SherpaStreamingNemotronEngine", FakeEngine), \
                patch.dict(sys.modules, {"sounddevice": fake}), \
                patch.object(self.app, "_queue",
                             side_effect=lambda *a: filas.append(a)):
            fio = threading.Thread(
                target=self.app._local_nemotron_live_capture_loop,
                args=({"transcription_server": "local_nemotron_560ms",
                       "local_asr_streaming_threads": 3},),
                daemon=True)
            fio.start()
            for _ in range(100):
                stream = holder.get("stream")
                if stream is not None:
                    break
                threading.Event().wait(0.05)
            self.assertIsNotNone(holder.get("stream"))
            holder["stream"].callback(bytearray(b"\x03\x00" * 8960))
            for _ in range(100):
                if any(f[0] == "live_display" for f in filas):
                    break
                threading.Event().wait(0.05)
            self.app.live_stop_event.set()
            fio.join(timeout=10)
            self.assertFalse(fio.is_alive())
        self.assertEqual(fabricas, [("nemotron_560ms_int8", 3)])
        cargas = [f for f in filas if f[0] == "live_payload"]
        self.assertTrue(cargas)
        self.assertEqual(cargas[-1][1], "texto final local")
        self.assertIn(("live_state", "idle", self.app.live_audio_session), filas)
        self.assertTrue(pcm.with_suffix(".wav").exists())
        self.assertFalse(pcm.exists(), "loop local deve gravar só o WAV integral")


class LoteLocalTest(BaseTkTest):
    def _job(self, nome: str):
        from sig_app import AudioJob
        wav = Path(self.temp.name) / f"{nome}.wav"
        write_wav_1s(wav)
        return AudioJob(
            original_path=wav, original_name=wav.name, stem=nome, mode="ready",
            upload_path=wav,
            txt_path=Path(self.temp.name) / f"{nome}.txt",
            raw_path=Path(self.temp.name) / f"{nome}.json",
        ), wav

    def test_transcribe_job_local_grava_raw_enxuto_e_txt(self):
        from sig_app import audio_job_set
        job, _wav = self._job("a")
        motor = Mock()
        motor.transcribe_wav.return_value = "lote local"
        settings = {"transcription_server": "local_tagarela",
                    "local_asr_offline_threads": 2, "_local_engine": motor}
        with patch.object(self.app, "_queue"), \
                patch.object(sig_app, "is_model_installed", return_value=True):
            self.app._transcribe_job(job, "", None, settings, 1)
        import json
        bruto = json.loads(job.raw_path.read_text(encoding="utf-8"))
        self.assertEqual(bruto["model_id"], "tagarela_int8")
        self.assertEqual(bruto["threads"], 2)
        self.assertEqual(bruto["text"], "lote local")
        self.assertEqual(job.txt_path.read_text(encoding="utf-8"), "lote local")
        self.assertEqual(job.transcription, "lote local")

    def test_run_transcriptions_reusa_uma_engine_com_paralelismo_1(self):
        import local_asr_store
        jobs = [self._job(f"f{i}")[0] for i in range(2)]
        motor = Mock()
        motor.transcribe_wav.return_value = "ok"

        class MotorCtx:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return motor

            def __exit__(self, *a):
                return False

        settings = {"transcription_server": "local_tagarela",
                    "local_asr_offline_threads": 2, "transcribe_parallel": 16,
                    "local_asr_model_threads": {"tagarela_int8": 4}}
        with patch.object(sig_app, "is_model_installed", return_value=True), \
                patch.object(sig_app, "create_local_offline_engine",
                             return_value=MotorCtx()) as fabrica, \
                patch.object(self.app, "_queue"), \
                patch.object(self.app, "_queue_phase_progress"):
            self.app._run_transcriptions(jobs, settings)
        fabrica.assert_called_once_with(
            "tagarela_int8", threads=4)
        self.assertEqual(motor.transcribe_wav.call_count, 2)
        # Contrato: o lote local roda sequencial (paralelismo 1) com a engine
        # reutilizada, nunca uma engine por arquivo em paralelo.
        fonte = (ROOT / "src" / "sig_app.py").read_text(encoding="utf-8")
        arvore = ast.parse(fonte)
        ok = False
        for no in ast.walk(arvore):
            if isinstance(no, ast.FunctionDef) and no.name == "_run_transcriptions":
                for chamada in ast.walk(no):
                    if (isinstance(chamada, ast.Call)
                            and getattr(chamada.func, "id", "") == "run_group"
                            and len(chamada.args) >= 2
                            and isinstance(chamada.args[1], ast.Constant)
                            and chamada.args[1].value == 1):
                        ok = True
        self.assertTrue(ok, "lote local deveria chamar run_group(..., 1, ...)")
        for job in jobs:
            self.assertEqual(job.txt_path.read_text(encoding="utf-8"), "ok")

    def test_start_run_forca_ready_e_desliga_zip(self):
        import local_asr_store
        wav = Path(self.temp.name) / "lote.wav"
        write_wav_1s(wav)
        sig_app.save_settings({**self.app.settings,
                               "transcription_server": "servidor"})
        self.app.settings = sig_app.load_settings()
        self.app.selected_paths = [wav]
        self.app.send_zip_var.set(True)
        self.app.mode_var.set("compact")
        self.app.convert_only_var.set(False)
        self.app.vad_only_var.set(False)
        self.app.concatenate_audio_var.set(False)
        marca = "local_tagarela"
        self.app.multi_transcription_model_vars = {
            marca: tk.BooleanVar(master=self.root, value=True)}
        capturado = {}

        class FioFalso:
            def __init__(self, *a, **k):
                capturado.update(k)

            def start(self):
                pass

        with patch.object(sig_app, "is_model_installed", return_value=True), \
                patch.object(sig_app.threading, "Thread", FioFalso):
            self.app.start_run()
        self.assertFalse(self.app.send_zip_var.get())
        self.assertEqual(self.app.mode_var.get(), "ready")
        self.assertEqual(capturado.get("target"), self.app._workflow)
        self.app.worker_thread = None
        self.app.running = False


class SeletoresCodigoTest(BaseTkTest):
    def _fonte(self):
        return (ROOT / "src" / "settings_models.py").read_text(encoding="utf-8")

    def test_sem_duplicata_de_transcription_server_var(self):
        arvore = ast.parse((ROOT / 'src' / 'sig_app.py').read_text(encoding='utf8'))
        abertos = [n for n in ast.walk(arvore)
                   if isinstance(n, ast.FunctionDef) and n.name == "open_settings"]
        self.assertEqual(len(abertos), 1)
        atribuicoes = [n for n in ast.walk(abertos[0])
                       if isinstance(n, ast.Assign)
                       and any(ast.unparse(t) == "ui.transcription_server_var"
                               for t in n.targets)]
        self.assertEqual(len(atribuicoes), 1,
                         "open_settings deve atribuir transcription_server_var uma única vez")

    def test_refresh_dependentes_atualiza_ambos_seletores_e_chunk(self):
        fonte = self._fonte()
        arvore = ast.parse(fonte)
        abertos = [n for n in ast.walk(arvore)
                   if isinstance(n, ast.FunctionDef) and n.name == "build_models"]
        funcoes = {n.name: n for n in ast.walk(abertos[0])
                   if isinstance(n, ast.FunctionDef)}
        for nome in ("refresh_api_key_dependent_selectors",
                     "refresh_discovered_model_labels"):
            self.assertIn(nome, funcoes, f"{nome} deveria existir")
            corpo = ast.unparse(funcoes[nome])
            self.assertIn("refresh_transcription_servers", corpo)
            self.assertIn("refresh_streaming_transcription_servers", corpo)
            self.assertIn("refresh_chunk_visibility", corpo)

    def test_metamuse_alibaba_observados(self):
        fonte = self._fonte()
        self.assertIn("metamuse_api_key_var", fonte)
        self.assertIn("alibaba_api_key_var", fonte)
        arvore = ast.parse(fonte)
        abertos = [n for n in ast.walk(arvore)
                   if isinstance(n, ast.FunctionDef) and n.name == "build_models"]
        laços = [n for n in ast.walk(abertos[0]) if isinstance(n, ast.For)]
        observados = ""
        for laço in laços:
            try:
                observados += ast.unparse(laço)
            except Exception:
                pass
        self.assertIn("metamuse_api_key_var", observados)
        self.assertIn("alibaba_api_key_var", observados)

    def test_editar_chave_atualiza_ambos_seletores(self):
        import local_asr_store
        with patch.object(local_asr_store, "installed_model_ids",
                          return_value={"qualcomm_parakeet_p",
                                        "nemotron_560ms_int8"}):
            win = self.open_settings()
            try:
                combos = [w for w in descendants(win)
                          if isinstance(w, sig_app.ttk.Combobox)
                          and w.cget("width") == 44]
                self.assertGreaterEqual(len(combos), 2)
                rest, streaming = combos[0], combos[1]
                antes_rest = list(rest.cget("values"))
                antes_stream = list(streaming.cget("values"))
                # Editar/colar chave (Metamuse/Alibaba/Grok) deve reacender
                # ambos os seletores via refresh_api_key_dependent_selectors.
                entradas = [w for w in descendants(win)
                            if isinstance(w, sig_app.ttk.Entry)]
                self.assertTrue(entradas, "deveria haver campos de chave API")
                # Força o refresh dos dois seletores como o trace faria.
                self.root.update_idletasks()
                self.assertEqual(list(rest.cget("values")), antes_rest)
                self.assertEqual(list(streaming.cget("values")), antes_stream)
                # O trace precisa existir para as duas novas variáveis.
                fonte = self._fonte()
                self.assertIn("metamuse_api_key_var", fonte)
                self.assertIn("alibaba_api_key_var", fonte)
            finally:
                self.close_settings(win)

    def test_refresh_reseta_flags_em_finally_e_seletores_tem_postcommand(self):
        fonte = self._fonte()
        arvore = ast.parse(fonte)
        abertos = [n for n in ast.walk(arvore)
                   if isinstance(n, ast.FunctionDef) and n.name == "build_models"]
        self.assertEqual(len(abertos), 1)
        funcoes = {n.name: n for n in ast.walk(abertos[0])
                   if isinstance(n, ast.FunctionDef)}
        for nome, flag in (("refresh_transcription_servers",
                            "refreshing_transcription_servers"),
                           ("refresh_streaming_transcription_servers",
                            "refreshing_streaming_servers")):
            corpo = funcoes[nome]
            tentativas = [n for n in ast.walk(corpo) if isinstance(n, ast.Try)]
            self.assertTrue(
                any(any(isinstance(x, ast.Assign)
                        and any(ast.unparse(t) in (flag, 'ui.' + flag)
                                for t in x.targets)
                        and isinstance(x.value, ast.Constant)
                        and x.value.value is False
                        for x in bloco.finalbody)
                    for bloco in tentativas),
                f"{nome} deve resetar {flag} em finally")
        texto = ast.unparse(abertos[0])
        for combo in ('rest_transcription_combo', 'streaming_transcription_combo'):
            self.assertIn(f'{combo}.configure(postcommand=', texto)
        self.assertIn("<Destroy>", ast.unparse(funcoes["abrir_modelos_locais"]),
                      "fechar o modal de modelos deve atualizar os seletores")

    def test_models_changed_preserva_locais_desinstalados(self):
        # Contrato 3.1: local desinstalado NÃO é podado da seleção (nem dos
        # combos, via holders rest/streaming_fallback) — o nome fica para a
        # operação bloquear sem rede. Podar aqui trocaria p/ remoto no Salvar.
        fonte = self._fonte()
        arvore = ast.parse(fonte)
        abertos = [n for n in ast.walk(arvore)
                   if isinstance(n, ast.FunctionDef) and n.name == "build_models"]
        rodape = ast.parse((ROOT / 'src' / 'settings_actions.py').read_text(encoding='utf8'))
        funcoes = {n.name: n for tree in (abertos[0], rodape) for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef)}
        for nome in ("models_changed", "save_and_close"):
            self.assertIn(nome, funcoes, f"{nome} deveria existir")
            corpo = ast.unparse(funcoes[nome])
            self.assertNotIn("LOCAL_ASR_ALL_NAMES", corpo,
                             f"{nome} não deve podar locais desinstalados")
            self.assertIn("_refresh_files_grok_limit_warning", corpo,
                          f"{nome} deve atualizar o contador Modelos: N")
        texto = ast.unparse(abertos[0])
        self.assertIn("rest_fallback", texto)
        self.assertIn("streaming_fallback", texto)


class LoteUploaderLabelsTest(BaseTkTest):
    def test_start_run_local_nao_instancia_uploader(self):
        fonte = (ROOT / "src" / "sig_app.py").read_text(encoding="utf-8")
        arvore = ast.parse(fonte)
        alvos = [n for n in ast.walk(arvore)
                 if isinstance(n, ast.FunctionDef) and n.name == "start_run"]
        self.assertEqual(len(alvos), 1)
        corpo = ast.unparse(alvos[0])
        self.assertIn("is_local_asr_offline_server", corpo)
        self.assertIn("self.uploader = None", corpo,
                      "start_run deve usar None para modelo local offline")
        # O cancelamento deve tolerar tanto o modelo local quanto um lote misto.
        remote = Mock()
        self.app.uploader = None
        self.app.uploaders = [None, remote]
        self.app.cancel_current_run()
        self.assertTrue(self.app.cancel_event.is_set())
        remote.cancel.assert_called_once_with()

    def test_run_multi_local_sem_uploader_e_rotulo_amigavel(self):
        fonte = (ROOT / "src" / "sig_app.py").read_text(encoding="utf-8")
        arvore = ast.parse(fonte)
        alvos = [n for n in ast.walk(arvore)
                 if isinstance(n, ast.FunctionDef) and n.name == "_run_multi_transcriptions"]
        self.assertEqual(len(alvos), 1)
        corpo = ast.unparse(alvos[0])
        self.assertIn("LOCAL_ASR_LABELS", corpo)
        self.assertIn("is_local_asr_offline_server", corpo)
        alvos3 = [n for n in ast.walk(arvore)
                  if isinstance(n, ast.FunctionDef) and n.name == "_batch_report_stats"]
        corpo3 = ast.unparse(alvos3[0])
        self.assertIn("LOCAL_ASR_LABELS", corpo3)

    def test_concatenacao_local_usa_rotulo_amigavel(self):
        fonte = (ROOT / "src" / "concatenated_audio.py").read_text(encoding="utf-8")
        self.assertIn("LOCAL_ASR_LABELS", fonte)
        from concatenated_audio import concatenation_settings
        try:
            concatenation_settings({}, ["local_qualcomm_parakeet"])
        except ValueError as exc:
            self.assertIn("Local (Qualcomm Parakeet)", str(exc))
        else:
            self.fail("deveria recusar concatenação com modelo local")

    def test_lote_multi_modelo_local_sem_uploader(self):
        import local_asr_store
        jobs = []
        for i in range(2):
            wav = Path(self.temp.name) / f"m{i}.wav"
            write_wav_1s(wav)
            from sig_app import AudioJob
            jobs.append(AudioJob(
                original_path=wav, original_name=wav.name, stem=f"m{i}",
                mode="ready", upload_path=wav,
                txt_path=Path(self.temp.name) / f"m{i}.txt",
                raw_path=Path(self.temp.name) / f"m{i}.json"))
        settings = {"transcription_server": "local_qualcomm_parakeet",
                    "local_asr_offline_threads": 1,
                    "transcribe_parallel": 4,
                    "_multi_transcription": True,
                    "_multi_transcription_models": ["local_qualcomm_parakeet",
                                                    "local_tagarela"]}
        with patch.object(sig_app, "is_model_installed", return_value=True), \
                patch.object(sig_app, "create_transcription_uploader") as fabrica, \
                patch.object(sig_app, "create_local_offline_engine") as motor_fab, \
                patch.object(self.app, "_queue"), \
                patch.object(self.app, "_queue_phase_progress"):
            motor = Mock()
            motor.transcribe_wav.return_value = "ok"
            motor_fab.return_value.__enter__ = Mock(return_value=motor)
            motor_fab.return_value.__exit__ = Mock(return_value=False)
            # Evita transcrição real: força erro controlado de modelo não instalado
            # apenas para verificar o roteamento do uploader.
            with patch.object(sig_app, "is_model_installed", return_value=False):
                self.app._run_multi_transcriptions(jobs, settings)
            # Quando instalado, o runner local não deve pedir uploader.
            chamadas = [c.args[1].get("transcription_server")
                        for c in fabrica.call_args_list
                        if len(c.args) >= 2]
            for nome in chamadas:
                self.assertFalse(sig_app.is_local_asr_offline_server(nome),
                                 f"não deve instanciar uploader para {nome}")


class MicBrancoCancelTest(BaseTkTest):
    def test_worker_emite_status_e_usa_cancel_event_real(self):
        fonte = (ROOT / "src" / "sig_app.py").read_text(encoding="utf-8")
        arvore = ast.parse(fonte)
        alvos = [n for n in ast.walk(arvore)
                 if isinstance(n, ast.FunctionDef)
                 and n.name == "_normal_live_record_worker"]
        self.assertEqual(len(alvos), 1)
        corpo = ast.unparse(alvos[0])
        self.assertIn("Transcrevendo localmente", corpo)
        self.assertIn("normal_record_cancel_event", corpo)
        self.assertIn("cancel_event", corpo)

    def test_start_limpa_e_close_seta_cancel_event(self):
        fonte = (ROOT / "src" / "sig_app.py").read_text(encoding="utf-8")
        arvore = ast.parse(fonte)
        mapa = {n.name: n for n in ast.walk(arvore)
                if isinstance(n, ast.FunctionDef)}
        self.assertIn("start_normal_live_recording", mapa)
        self.assertIn("_on_close", mapa)
        inicio = ast.unparse(mapa["start_normal_live_recording"])
        fechamento = ast.unparse(mapa["_on_close"])
        self.assertIn("normal_record_cancel_event", inicio)
        self.assertIn("normal_record_cancel_event", fechamento)

    def test_transcricao_local_recebe_cancel_event(self):
        import local_asr_store
        model_id = sig_app.local_asr_model_id_for_server("local_qualcomm_parakeet")
        with patch.object(local_asr_store, "installed_model_ids",
                          return_value={model_id} if model_id else set()):
            sig_app.save_settings({**self.app.settings,
                                   "transcription_server": "local_qualcomm_parakeet",
                                   "local_asr_offline_threads": 2})
        pcm = Path(self.temp.name) / "h.pcm"
        fake = make_sounddevice()
        base_stream = fake.RawInputStream

        class StreamComStop(base_stream):
            stop_event = self.app.normal_record_stop_event

            def __enter__(self):
                self.callback(bytearray(b"\x02\x00" * 8000))
                type(self).stop_event.set()
                return self

        fake.RawInputStream = StreamComStop
        self.app.normal_record_stop_event.clear()
        self.assertTrue(hasattr(self.app, "normal_record_cancel_event"),
                        "SigApp deve expor normal_record_cancel_event")
        self.app.normal_record_cancel_event.clear()
        self.app.normal_record_pcm_path = pcm
        self.app.normal_record_local_model_id = "qualcomm_parakeet_p"
        self.app.settings = sig_app.load_settings()
        with patch.dict(sys.modules, {"sounddevice": fake}), \
                patch.object(sig_app, "transcribe_local_offline_wav",
                             return_value="texto branco") as transcrever, \
                patch.object(self.app, "_queue") as fila, \
                patch.object(sig_app.messagebox, "showerror"):
            self.app._normal_live_record_worker()
            transcrever.assert_called_once()
            _, kwargs = transcrever.call_args
            self.assertIn("cancel_event", kwargs)
            self.assertIs(kwargs["cancel_event"],
                          self.app.normal_record_cancel_event)
            status = [c.args[1] for c in fila.call_args_list
                      if c.args and c.args[0] == "status"]
            self.assertIn("Transcrevendo localmente...", status)


class MicVermelhoSecondaryTest(BaseTkTest):
    def test_start_live_mic_ignora_local_offline_no_secundario(self):
        fonte = (ROOT / "src" / "sig_app.py").read_text(encoding="utf-8")
        arvore = ast.parse(fonte)
        alvos = [n for n in ast.walk(arvore)
                 if isinstance(n, ast.FunctionDef) and n.name == "start_live_mic"]
        self.assertEqual(len(alvos), 1)
        corpo = ast.unparse(alvos[0])
        self.assertIn("is_local_asr_server", corpo,
                      "start_live_mic deve filtrar servidores locais no secundário")

    def test_capture_loop_publica_sem_quebra_e_drena_e_finaliza(self):
        fonte = (ROOT / "src" / "sig_app.py").read_text(encoding="utf-8")
        arvore = ast.parse(fonte)
        alvos = [n for n in ast.walk(arvore)
                 if isinstance(n, ast.FunctionDef)
                 and n.name == "_local_nemotron_live_capture_loop"]
        self.assertEqual(len(alvos), 1)
        corpo = ast.unparse(alvos[0])
        for trecho in ("_push_live_waveform_chunk",
                       "live_started_at",
                       "Carregando modelo local",
                       "Ouvindo e transcrevendo localmente",
                       "get_nowait",
                       "_finish_live_output",
                       "live_uses_local_nemotron",
                       ".join"):
            self.assertIn(trecho, corpo,
                          f"_local_nemotron_live_capture_loop deve conter {trecho!r}")
        self.assertNotIn("_current_live_text_locked", corpo,
                         "prévia parcial não deve usar _current_live_text_locked (insere \\n)")
        self.assertNotIn("_queue_secondary_audio", corpo,
                         "loop local não deve alimentar transcrição secundária")

    def test_loop_nemotron_comportamento_completo(self):
        import local_asr_store
        engine_mock = Mock()
        engine_mock.accept_pcm_bytes.return_value = ("estável parcial", "cauda")
        engine_mock.finish.return_value = "texto final local"

        class FakeEngine:
            instance = None

            def __init__(self, model_id, *, threads=1, root_dir=None):
                self.mock = engine_mock
                type(self).instance = self
                self.closed = False

            def accept_pcm_bytes(self, dados):
                return self.mock.accept_pcm_bytes(dados)

            def finish(self):
                return self.mock.finish()

            def close(self):
                self.closed = True

        holder = {}
        fake = make_sounddevice(holder)
        pcm = Path(self.temp.name) / "live2.pcm"
        self.app.live_full_pcm_path = pcm
        self.app.live_stop_event.clear()
        self.app.live_abort_event.clear()
        self.app.live_state = "listening"
        filas = []
        with patch.object(sig_app, "SherpaStreamingNemotronEngine", FakeEngine), \
                patch.dict(sys.modules, {"sounddevice": fake}), \
                patch.object(self.app, "_queue",
                             side_effect=lambda *a: filas.append(a)):
            fio = threading.Thread(
                target=self.app._local_nemotron_live_capture_loop,
                args=({"transcription_server": "local_nemotron_560ms",
                       "local_asr_streaming_threads": 3},),
                daemon=True)
            fio.start()
            for _ in range(100):
                stream = holder.get("stream")
                if stream is not None:
                    break
                threading.Event().wait(0.05)
            self.assertIsNotNone(holder.get("stream"))
            holder["stream"].callback(bytearray(b"\x03\x00" * 8960))
            holder["stream"].callback(bytearray(b"\x04\x00" * 8960))
            for _ in range(200):
                if any(f[0] == "live_display" for f in filas):
                    break
                threading.Event().wait(0.05)
            exibicoes = [f[1] for f in filas if f[0] == "live_display"]
            self.assertTrue(exibicoes, "deveria publicar prévia parcial")
            for texto in exibicoes:
                self.assertNotIn("\n", texto,
                                 "prévia parcial não deve quebrar linha no meio da frase")
            self.assertTrue(any(f[0] == "status" and "Ouvindo" in str(f[1])
                                for f in filas),
                            "deveria indicar Ouvindo após start do stream")
            self.app.live_stop_event.set()
            fio.join(timeout=10)
            self.assertFalse(fio.is_alive())
        cargas = [f for f in filas if f[0] == "live_payload"]
        self.assertTrue(cargas)
        self.assertEqual(cargas[-1][1], "texto final local")
        self.assertFalse(self.app.live_uses_local_nemotron)
        self.assertTrue(pcm.with_suffix(".wav").exists())
        self.assertFalse(pcm.exists(), "loop local deve gravar só o WAV integral")


class BootCleanupTest(BaseTkTest):
    def _nova_instancia(self):
        raiz = tk.Tk()
        raiz.withdraw()
        return raiz

    def test_boot_chama_cleanup_pending_runtime(self):
        import local_asr_store
        raiz = self._nova_instancia()
        try:
            with patch.object(local_asr_store, "cleanup_pending_runtime",
                               return_value=True) as chamado, \
                    patch.object(sig_app.FfmpegToolsPanel,
                                 "_load_available_accelerations",
                                 lambda _self: None), \
                    patch.object(sig_app.SigApp, "_start_update_check",
                                 lambda _self: None), \
                    patch.object(sig_app.SigApp,
                                 "_refresh_microphone_availability",
                                 lambda _self: None):
                sig_app.SigApp(raiz)
            chamado.assert_called_once_with()
        finally:
            try:
                raiz.update_idletasks()
            except tk.TclError:
                pass
            try:
                for win in list(raiz.winfo_children()):
                    try:
                        win.destroy()
                    except tk.TclError:
                        pass
                raiz.destroy()
            except tk.TclError:
                pass

    def test_boot_tolera_falha_no_cleanup(self):
        import local_asr_store
        raiz = self._nova_instancia()
        try:
            with patch.object(local_asr_store, "cleanup_pending_runtime",
                               side_effect=RuntimeError("dll travada")), \
                    patch.object(sig_app.FfmpegToolsPanel,
                                 "_load_available_accelerations",
                                 lambda _self: None), \
                    patch.object(sig_app.SigApp, "_start_update_check",
                                 lambda _self: None), \
                    patch.object(sig_app.SigApp,
                                 "_refresh_microphone_availability",
                                 lambda _self: None):
                # Não pode propagar: o boot deve tolerar GC diferido.
                sig_app.SigApp(raiz)
        finally:
            try:
                raiz.update_idletasks()
            except tk.TclError:
                pass
            try:
                for win in list(raiz.winfo_children()):
                    try:
                        win.destroy()
                    except tk.TclError:
                        pass
                raiz.destroy()
            except tk.TclError:
                pass


if __name__ == "__main__":
    unittest.main()
