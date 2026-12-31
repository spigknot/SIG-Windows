"""Contrato do player MCI com o Windows, sem abrir áudio ou vídeo real."""
import ctypes
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from ffmpeg_tools_panel import EmbeddedMediaPlayer


@unittest.skipUnless(os.name == 'nt', 'interface MCI do Windows')
class PlayerTest(unittest.TestCase):
    def setUp(self):
        self.player = EmbeddedMediaPlayer()
        self.source = Path('Vídeo de teste.mp4').resolve()
        self.canvas = Mock()
        self.canvas.winfo_id.return_value = 42
        self.canvas.winfo_width.return_value = 0
        self.canvas.winfo_height.return_value = 360
        self.commands = []

    def test_comandos_e_conversao_de_milissegundos(self):
        def send(command, buffer, length, window):
            self.commands.append(command)
            if buffer is not None:
                buffer.value = '2750'
            return 0

        with patch.object(ctypes.windll.winmm, 'mciSendStringW', side_effect=send):
            self.assertTrue(self.player.open(self.source, self.canvas))
            self.assertTrue(self.player.play(1.5))
            self.player.pause()
            self.player.seek(-1)
            self.assertEqual(self.player.position(), 2.75)
            self.player.close()
            self.player.close()
            self.assertFalse(self.player.play(0))
        self.assertEqual(self.commands, [
            f'open "{self.source}" type mpegvideo alias sig_ffmpeg_preview',
            'set sig_ffmpeg_preview time format milliseconds',
            'window sig_ffmpeg_preview handle 42',
            'put sig_ffmpeg_preview destination at 0 0 1 360',
            'play sig_ffmpeg_preview from 1500', 'pause sig_ffmpeg_preview',
            'seek sig_ffmpeg_preview to 0', 'status sig_ffmpeg_preview position',
            'close sig_ffmpeg_preview',
        ])

    def test_falha_ao_vincular_janela_libera_alias(self):
        with patch.object(ctypes.windll.winmm, 'mciSendStringW', side_effect=[0, 0, 1, 0]) as send:
            self.assertFalse(self.player.open(self.source, self.canvas))
            self.assertFalse(self.player.opened)
            self.assertEqual(send.call_args.args[0], 'close sig_ffmpeg_preview')
            self.assertEqual(self.player.position(), 0.0)
