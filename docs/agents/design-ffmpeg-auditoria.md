# Contratos de edição e conversão de vídeo

Base da revisão: `1b00df6`. Os números abaixo referem-se à auditoria de 13 itens e às linhas **antes** das correções.

| Item | Diagnóstico | Evidência e decisão |
|---|---|---|
| 1 | Confirmado | `src/ffmpeg_tools_panel.py:3941–3958,4867,5586`: quadro codificado usado como quadro exibido. Aplicar a matriz antes do filtro da UI. |
| 2 | Confirmado | `src/video_conversion.py:1344,1467,1493–1523,1576`, `src/video_convert_tab.py:3338` e `src/ffmpeg_tools_panel.py:7355–7359,7941–8001,8673–8726`: desativação explícita de capítulos ou manifesto como fonte de tags. Em uma única origem, restaurar tags e capítulos na saída, mesmo sem áudio. Em junções não atribuir capítulos de um clipe a outro. |
| 3 | Confirmado | `src/ffmpeg_tools_panel.py:7508–7511` e `src/video_conversion.py:480,558–565`: o fallback não distingue tag horária de matriz anti-horária e presume índices 0/1. Normalizar na leitura da fonte. |
| 4 | Parcial | `src/media_probe.py:36–44`, `src/ffmpeg_tools_panel.py:5022,5066,5286,6366–6400,7028,7442`, `src/video_convert_tab.py:1220,1308,1365,1418–1472`: já havia limite de 30 s em uma sonda, mas não cancelamento por geração; a espera após leitura não limita leitura bloqueada. Não chamar Tk nos trabalhadores. |
| 5 | Parcial | `src/video_convert_tab.py:2852–2901,3206`, `src/ffmpeg_tools_panel.py:5805`, `src/ffmpeg_recovery.py:127–134`: limpeza tardia, oferta desconectada, journal persistente. A pasta já era removida em sucesso/cancelamento; falha pode ser recuperável. Não apagar dados de uma retomada pendente. |
| 6 | Confirmado | `src/video_encoders.py:71`, `src/video_convert_tab.py:3495–3504`: MPEG-4 Part 2 anunciado como AVC. Não substituir o codec solicitado. |
| 7 | Parcial | `src/ffmpeg_tools_panel.py:6578,6610–6618,7121–7135`: seleção de extensão de giro reutilizada no corte. A checagem citada é de compatibilidade, não uma validação da saída. |
| 8 | Parcial | `src/ffmpeg_tools_panel.py:6900–6922,7295–7359,8098,8691`: os mapas variam, inclusive `a?` (todos os áudios); não presumir perda universal. Explicitar descarte onde o plano não preserva faixas. |
| 9 | Confirmado | `src/ffmpeg_tools_panel.py:8099,8115`: faltava sinalizar hvc1 na codificação HEVC para Apple e considerar o remux. |
| 10 | Parcial | `src/ffmpeg_tools_panel.py:6924–6940,8768–8799,9138–9156` e `src/video_convert_tab.py:3481–3505`: já havia conferência das peças TS e de tempos/áudio, não do perfil final e ordem dos átomos. Divergências no painel continuam sendo avisos, conforme `_validate_completed_output`. |
| 11 | Confirmado | `src/video_convert_tab.py:957–964,2097–2100`, `src/video_conversion.py:202–215`: decisão agregada e retorno do NVENC inviável sem alternativa. Usar o plano por item. |
| 12 | Confirmado | `src/ffmpeg_tools_panel.py:7567–7571,7641–7651,8029`: sentido implícito e referência fixa em vez do perfil escolhido. |
| 13 | Confirmado | `src/video_convert_tab.py:2621–2624,2730–2734,3364–3372`, `src/ffmpeg_tools_panel.py:6019–6024,6083–6091`: checagem e mudança de nome não serializadas. Cancelamento e publicação compartilham o mesmo bloqueio; uma publicação já efetivada não sofre rollback. Registrar o argv realmente iniciado. |

Verificação: casos sintéticos assimétricos, capítulos e faixas com os binários de distribuição; testes determinísticos para concorrência e falhas de validação; suíte `unittest` e smoke no desktop de testes. Não alterar versão nem publicar.
