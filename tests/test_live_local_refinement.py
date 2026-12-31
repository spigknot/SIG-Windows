"""Regressões de privacidade e sessão com microfone e provedores simulados."""
import sys
import threading
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from tests.test_local_asr_ui import BaseTkTest, make_sounddevice, sig_app, write_wav_1s


class LocalSessionTest(BaseTkTest):
    def _drain_ui(self):
        # A volta a idle pode chegar em outro quadro; não iniciar o próximo
        # refinamento antes de consumir todas as mensagens da captura simulada.
        for _ in range(100):
            self.app._poll_ui_queue()
            if not self.app._ui_pending and self.app.ui_queue.empty():
                return
        self.fail('fila de captura não esvaziou')

    def test_local_ignora_selecao_remota_do_lote(self):
        app = self.app
        settings = dict(app.settings, transcription_streaming_server='local_nemotron_560ms')
        with patch.dict(sys.modules, sounddevice=make_sounddevice()), \
                patch.object(sig_app, 'load_settings', return_value=settings), \
                patch.object(sig_app, 'is_model_installed', return_value=True), \
                patch.object(app, '_selected_multi_transcription_model_names', return_value=['servidor']), \
                patch.object(threading.Thread, 'start', autospec=True) as start, \
                patch.object(sig_app, 'create_transcription_uploader') as uploader:
            app.start_live_mic()
            self.assertTrue(app.live_uses_local_nemotron)
            self.assertFalse(app.live_secondary_active)
            self.assertIsNone(app.live_secondary_audio_queue)
            self.assertEqual([c.args[0]._target for c in start.call_args_list],
                             [app._local_nemotron_live_capture_loop])
            uploader.assert_not_called()

    def test_pausa_preserva_blocos_anteriores_sem_encaminhar_audio(self):
        app = self.app
        pcm = Path(self.temp.name) / 'captura.pcm'
        app.live_full_pcm_path = pcm
        app.live_state = 'listening'
        app.live_output_finished = False
        sd = make_sounddevice()
        bloco = b'\x04\x00' * 2048
        def start(stream):
            stream.callback(bloco)
            app.live_state = 'paused'
            stream.callback(b'\x02\x00' * 128)
        sd.RawInputStream.start = start
        engine = Mock()
        engine.accept_pcm_bytes.return_value = ('original', '')
        engine.finish.return_value = 'original'
        with patch.dict(sys.modules, sounddevice=sd), \
                patch.object(sig_app, 'SherpaStreamingNemotronEngine', return_value=engine), \
                patch.object(app, '_queue_secondary_audio') as enviar:
            # O stop ocorre apenas após consumir a fila, mesmo pausado.
            import queue
            real_queue = queue.Queue
            class Fila(real_queue):
                def get(self, *args, **kwargs):
                    result = super().get(*args, **kwargs)
                    app.live_stop_event.set()
                    return result
            with patch.object(queue, 'Queue', Fila):
                app._local_nemotron_live_capture_loop({'transcription_server': 'local_nemotron_320ms'})
            engine.accept_pcm_bytes.assert_called_once_with(bloco)
            enviar.assert_not_called()
            self.assertFalse(pcm.exists())
            with wave.open(str(pcm.with_suffix('.wav'))) as audio:
                self.assertEqual(audio.readframes(4096), bloco)
            self.assertTrue(app.live_refinement_available)

    def test_websockets_gravam_um_so_wav_para_estrela(self):
        app = self.app
        bloco = b'\x05\x00' * 1024

        class Mic:
            def __init__(self, **kwargs):
                self.callback = kwargs['callback']

            def __enter__(self):
                app.live_started_at = 1
                self.callback(bloco, 1024, None, None)
                app.live_state = 'paused'
                self.callback(bytes(2048), 1024, None, None)
                app.live_state = 'listening'
                self.callback(bloco, 1024, None, None)
                app.live_stop_event.set()
                return self

            def __exit__(self, *_):
                return False

        for provider in ('alibaba', 'metamuse', 'elevenlabs', 'assemblyai', 'deepgram', 'grok'):
            with self.subTest(provider=provider), patch('sounddevice.RawInputStream', Mic), \
                    patch.object(sig_app, 'create_transcription_uploader') as upload:
                app._clear_live_integral_audio()
                app.live_state = 'listening'
                app.live_output_finished = False
                app.live_stop_event.clear()
                app.live_full_pcm_path = pcm = Path(self.temp.name) / (provider + '.pcm')
                getattr(app, '_' + provider + '_live_capture_loop')({provider + '_api_key': 'test'})
                app.live_committed_text = 'original'
                app.live_timestamped_transcript_text = '00:00 original'
                app._consolidate_live_text_now()
                self._drain_ui()
                self.assertEqual(app.live_state, 'idle')
                self.assertTrue(app.live_refinement_available)
                self.assertEqual(app.live_refinement_wav, pcm.with_suffix('.wav'))
                self.assertFalse(pcm.exists())
                with wave.open(str(app.live_refinement_wav)) as wav:
                    self.assertEqual(wav.readframes(9999), bloco * 2)
                app.settings['transcription_server'] = 'local_tagarela'
                with patch.object(sig_app, 'read_rest_transcription_servers', return_value=[{'name': 'local_tagarela'}]), \
                        patch.object(sig_app, 'transcribe_local_offline_wav', return_value='refino') as refine, \
                        patch.object(threading.Thread, 'start', lambda t: t.run()):
                    app.refine_live_transcript()
                    self._drain_ui()
                    self.assertEqual(refine.call_args.args[1], pcm.with_suffix('.wav'))
                    self.assertEqual(app._live_text_value(), 'refino')
                upload.assert_not_called()

    def test_limpeza_protege_gravacao_branca_e_wav_da_estrela(self):
        app = self.app
        app.normal_recording = True
        self.assertTrue(app._transcriptions_temp_busy())
        app.normal_recording = False
        source = self._prepare()
        wav = source.parent / 'temp_live' / 'test.wav'
        wav.parent.mkdir()
        write_wav_1s(wav)
        app.live_refinement_wav = wav
        other = wav.with_suffix('.tmp')
        other.touch()
        panel = app.transcriptions_panel
        panel._temp_dir = lambda: wav.parent
        with patch.object(sig_app.messagebox, 'askyesno', return_value=True), patch.object(sig_app.messagebox, 'showinfo'):
            panel.clear_temp()
        self.assertTrue(wav.exists())
        self.assertFalse(other.exists())

    def _prepare(self, name='local_tagarela'):
        app = self.app
        wav = Path(self.temp.name) / 'audio.wav'
        write_wav_1s(wav)
        app.live_refinement_wav = wav
        app.live_refinement_available = True
        app._set_live_timestamp_payload('original')
        app.settings['transcription_refinement_server'] = 'ignorar_preferencia_antiga'
        app.settings['transcription_server'] = name
        app._set_live_state('idle')
        return wav

    def test_estrela_local_reutiliza_wav_e_recupera_original(self):
        app = self.app
        for nome in ('local_tagarela', 'local_qualcomm_parakeet'):
            wav = self._prepare(nome)
            with patch.object(sig_app, 'read_rest_transcription_servers', return_value=[{'name': nome}]), \
                    patch.object(sig_app, 'transcribe_local_offline_wav', return_value='refinada') as local, \
                    patch.object(sig_app, 'create_transcription_uploader') as rede, \
                    patch.object(threading.Thread, 'start', lambda thread: thread.run()), \
                    patch.object(sig_app.messagebox, 'askyesno', return_value=True) as confirm:
                self.assertEqual(app.live_refinement_button.winfo_manager(), 'place')
                app.live_refinement_button.invoke()
                app._poll_ui_queue()
                local.assert_called_once()
                self.assertEqual(local.call_args.args[1], wav)
                rede.assert_not_called()
                confirm.assert_not_called()
                self.assertEqual(app._live_text_value(), 'refinada')
                self.assertEqual(app.live_plain_transcript_text, 'refinada')
                self.assertEqual(app.last_live_transcript_text, 'original')
                app.live_recover_button.invoke()
                self.assertEqual(app._live_text_value(), 'original')
                self.assertEqual(app.live_plain_transcript_text, 'original')

    def test_branco_invalida_estrela_e_resposta_antiga(self):
        app = self.app
        wav = self._prepare()
        token = app.live_refinement_cancel
        with patch.dict(sys.modules, sounddevice=make_sounddevice()), \
                patch.object(sig_app, 'load_settings', return_value=dict(app.settings, transcription_server='servidor')), \
                patch.object(threading.Thread, 'start'), patch.object(sig_app.messagebox, 'askyesno', return_value=True):
            app.start_normal_live_recording()
            self.assertTrue(app.normal_recording)
            self.assertFalse(app.live_refinement_available)
            self.assertFalse(wav.exists())
            self.assertFalse(app.live_refinement_button.winfo_manager())
            app._queue('live_refinement_done', token, 'antiga', 'ignorar')
            app._poll_ui_queue()
            self.assertNotEqual(app._live_text_value(), 'antiga')

    def test_editor_substituido_nao_reenvia_audio_antigo(self):
        app = self.app
        self._prepare()
        app.live_text.delete('1.0', 'end')
        app.live_text.insert('1.0', 'outra entrevista')
        self.root.update()
        self.assertFalse(app.live_refinement_button.winfo_manager())
        with patch.object(threading.Thread, 'start') as start:
            app.live_refinement_button.invoke()
            start.assert_not_called()

    def test_cancelamento_descarta_previa_pendente_e_resposta(self):
        app = self.app
        wav = self._prepare()
        session = app.live_audio_session
        app._set_live_state('finalizing')
        app._queue('live_display', 'prévia antiga', session)
        app._queue('live_payload', 'antiga', '', False, session)
        app._queue('live_refinement_done', app.live_refinement_cancel, 'tardia', 'ignorar')
        app.cancel_live_mic()
        app._poll_ui_queue()
        self.assertFalse(wav.exists())
        self.assertEqual(app._live_text_value(), 'original')
        self.assertFalse(app.live_refinement_button.winfo_manager())

    def test_estrela_nao_desloca_microfone_nem_cronometro(self):
        app = self.app
        self.root.geometry('+10000+10000')
        self.root.deiconify()
        app.select_main_tab('live')
        self.root.update()
        def coords():
            return [(w.winfo_rootx(), w.winfo_rooty()) for w in (app.live_mic_canvas, app.live_timer_label)]
        pos = coords()
        self._prepare()
        self.root.update()
        self.assertEqual(coords(), pos)
        star = app.live_refinement_button
        self.assertTrue(star.winfo_viewable())
        color = sig_app.ttk.Style(star).lookup(star.cget('style'), 'foreground')
        self.assertEqual(star.winfo_rgb(color), star.winfo_rgb('#F5C400'))
        self.assertGreaterEqual(star.winfo_rootx(), pos[0][0] + app.live_mic_canvas.winfo_width())
        self.assertGreaterEqual(star.winfo_rooty(), pos[1][1] + app.live_timer_label.winfo_height())
        self.assertLessEqual(star.winfo_y() + star.winfo_height(), star.master.winfo_height())

    def test_sem_modelo_ou_sem_arquivo_nao_envia(self):
        app = self.app
        wav = self._prepare()
        with patch.object(sig_app, 'read_rest_transcription_servers', return_value=[]), \
                patch.object(sig_app.messagebox, 'askyesno') as confirm, patch.object(threading.Thread, 'start') as start:
            app.live_refinement_button.invoke()
            self.assertIn('modelo', app.status_var.get().lower())
            wav.unlink()
            app.live_refinement_button.invoke()
            self.assertFalse(app.live_refinement_available)
            confirm.assert_not_called()
            start.assert_not_called()

    def test_remoto_exige_confirmacao_e_preserva_original_em_erro(self):
        app = self.app
        wav = self._prepare(sig_app.GROK_API_NAME)
        app.settings['grok_api_key'] = 'chave-ficticia'
        with patch.object(sig_app, 'read_rest_transcription_servers', return_value=[{'name': sig_app.GROK_API_NAME}]), \
                patch.object(sig_app, 'create_transcription_uploader') as factory, \
                patch.object(threading.Thread, 'start', lambda thread: thread.run()), \
                patch.object(sig_app.messagebox, 'askyesno', side_effect=[False, True, True, True]):
            app.live_refinement_button.invoke()
            factory.assert_not_called()
            post = factory.return_value.post_file
            post.side_effect = [(500, 'erro'), (200, ' '), (200, 'final')]
            for expected in ('original', 'original', 'final'):
                app.live_refinement_button.invoke()
                app._poll_ui_queue()
                self.assertEqual(app._live_text_value(), expected)
                self.assertEqual(app.last_live_transcript_text, 'original')
                self.assertEqual(app.live_state, 'idle')
            self.assertEqual(post.call_args.args[1], wav)
