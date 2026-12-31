# MODULE-MAP — inventário de arquivos do SIG Windows

Bússola do app desktop Tkinter (`onedir`, Python 3.11): onde mora cada
responsabilidade. Escolha a rota pela tabela abaixo.

## Rotas por tarefa

Ids são estáveis (renomear quebra contrato); links são relativos ao
repositório.

| id | pedido/sinônimos | primeiro arquivo | prova/teste ou guia |
|---|---|---|---|
| abrir-app-e-abas | janela principal, tela inicial, abas, Configurações, Ocorrência, Ondas | [src/sig_app.py](src/sig_app.py) `SigApp` | [tests/test_tools_tabs_layout.py](tests/test_tools_tabs_layout.py) |
| fila-interface | fluidez, agrupamento de estados e rolagem do log | [src/ui_drain.py](src/ui_drain.py), [SigApp](src/sig_app.py) `_poll_ui_queue` | [fila](tests/test_ui_drain.py), [rolagem](tests/test_activity_log_scroll.py) |
| despacho-interface | mensagens dos workers, ordem do log e tratamento de erros | [src/ui_dispatch.py](src/ui_dispatch.py) `HANDLERS` | [tests/test_ui_drain.py](tests/test_ui_drain.py) |
| fluxo-lote | sequência de conversão, VAD, envio, histórico e relatório final | [src/batch_workflow.py](src/batch_workflow.py) | [tests/test_batch_workflow.py](tests/test_batch_workflow.py) |
| controle-lote | cancelamento, relatório parcial, progresso e encerramento de processos | [src/batch_control.py](src/batch_control.py) | [parcial](tests/test_batch_cancel_partial_report.py), [progresso](tests/test_phase_counters.py) |
| widget-slider-tooltip | slider, tooltip, NodeSlider, ícone, olho, varinha | [src/ui_widgets.py](src/ui_widgets.py) `NodeSlider` | [tests/test_parallel_slider.py](tests/test_parallel_slider.py) |
| previa-a4-zoom | prévia do documento muda de largura, zoom 25/50/100, A4 físico, caixa da prévia | [src/sig_app.py](src/sig_app.py) `_document_preview_stage_width` | [tests/test_document_templates.py](tests/test_document_templates.py) |
| stt-transcricao | transcrever, provedor STT, upload, lote, diarização | [src/stt_clients.py](src/stt_clients.py) | [tests/test_stt_provider_rules.py](tests/test_stt_provider_rules.py) |
| parsing-resposta-stt | texto, timestamps, palavras, JSON do provedor | [src/transcription_parsing.py](src/transcription_parsing.py) | [tests/test_transcription_parsing.py](tests/test_transcription_parsing.py) |
| vad-worker-silero-web | worker de VAD, Silero, WebRTC, cortar silêncio, WAV só com voz | [src/vad_worker.py](src/vad_worker.py) | [tests/test_vad_parallel.py](tests/test_vad_parallel.py) |
| vad-fanout-paralelo | processos VAD, cancelamento, `SigApp._run_vad_on_jobs`, `split_balanced` | [src/vad_runner.py](src/vad_runner.py), [src/vad_process.py](src/vad_process.py), [divisão](src/batch_execution.py) | [paralelismo](tests/test_vad_parallel.py), [Job Object](tests/test_vad_process.py), [worker](tests/test_vad_worker_r1.py) |
| converter-video | Converter, preset, encoder, GPU/CPU, fila adaptativa | [src/video_convert_tab.py](src/video_convert_tab.py) | [tests/test_video_conversion.py](tests/test_video_conversion.py) |
| ffmpeg-ferramentas | cortar, juntar, extrair, girar, inserir áudio, player | [src/ffmpeg_tools_panel.py](src/ffmpeg_tools_panel.py) | [tests/test_ffmpeg_tools_logic.py](tests/test_ffmpeg_tools_logic.py) |
| ffmpeg-timelines | marcadores de corte, posição e ondas da inserção de áudio | [src/ffmpeg_timelines.py](src/ffmpeg_timelines.py) | [tests/test_range_timeline.py](tests/test_range_timeline.py) |
| ffmpeg-player-mci | abrir, vincular à janela, reproduzir, buscar e fechar a prévia MCI | [src/ffmpeg_preview_player.py](src/ffmpeg_preview_player.py) | [tests/test_ffmpeg_preview_player.py](tests/test_ffmpeg_preview_player.py) |
| ffmpeg-resultados | cartões de resultado, acompanhamento de etapas e comandos no log | [src/ffmpeg_task_results.py](src/ffmpeg_task_results.py) | [cartões](tests/test_ffmpeg_result_cards.py), [comandos](tests/test_ffmpeg_command_block.py) |
| ffmpeg-perfis | mídia, faixas de áudio, aceleração, avisos da fonte e cópia de áudio | [src/ffmpeg_media_profiles.py](src/ffmpeg_media_profiles.py) | [perfis](tests/test_audio_track_profiles.py), [cópia](tests/test_ffmpeg_extract_copy.py), [contrato](tests/test_modularizacao_contrato.py) |
| ffmpeg-divergencia-aviso | saída concluída divergente, validação falha vira aviso, staged | [src/ffmpeg_tools_panel.py](src/ffmpeg_tools_panel.py) `_validate_completed_output` | [tests/test_ffmpeg_recovery_integration.py](tests/test_ffmpeg_recovery_integration.py) |
| diarias-documentos | Diárias, mapa, requerimento, escala, PDF, impressão | [src/diarias_workflow.py](src/diarias_workflow.py) | [tests/test_diarias_mapa.py](tests/test_diarias_mapa.py) |
| docx-modelos-word | Word, DOCX, modelo, PDF via Word | [src/documents.py](src/documents.py) | [tests/test_document_templates.py](tests/test_document_templates.py) |
| prompts-editaveis | prompt do histórico/oitiva/qualificação, Padrao, R2 | [src/prompt_store.py](src/prompt_store.py) | [tests/test_prompt_store.py](tests/test_prompt_store.py) |
| settings-e-chaves | settings.json, DEFAULT_SETTINGS, normalizar, chave API | [src/settings_store.py](src/settings_store.py) | [tests/test_api_key_import.py](tests/test_api_key_import.py) |
| configuracoes-api | campos, importação e visibilidade das chaves | [src/settings_api.py](src/settings_api.py) | [tests/test_api_key_visibility.py](tests/test_api_key_visibility.py) |
| janela-configuracoes | navegação, tamanho natural e abertura sob demanda | [src/settings_window.py](src/settings_window.py) | [tests/test_settings_performance.py](tests/test_settings_performance.py) |
| configuracoes-rodape | Salvar, Cancelar e Voltar durante edição de perfil | [src/settings_actions.py](src/settings_actions.py) | [tests/test_diarias_settings_ui.py](tests/test_diarias_settings_ui.py) |
| configuracoes-avancado | paralelismo e perfis de palavras-chave | [src/settings_advanced.py](src/settings_advanced.py) | [tests/test_cpu_cores.py](tests/test_cpu_cores.py) |
| configuracoes-prompts | abertura do editor na primeira visita | [src/settings_prompts.py](src/settings_prompts.py) | [tests/test_settings_performance.py](tests/test_settings_performance.py) |
| configuracoes-modelos | seletores REST, streaming, modelos locais e de texto | [src/settings_models.py](src/settings_models.py) | [tests/test_local_asr_ui.py](tests/test_local_asr_ui.py) |
| configuracoes-policial | Oitiva, campos do policial e perfis de Diárias | [src/settings_police.py](src/settings_police.py) | [tests/test_diarias_settings_ui.py](tests/test_diarias_settings_ui.py) |
| historico-transcricoes | histórico de tabelas, renomear, juntar, exportar, temporários | [src/transcription_history.py](src/transcription_history.py) | [tests/test_transcription_history.py](tests/test_transcription_history.py) |
| qr-code | QR Code, histórico de QR, matriz, Reed-Solomon, copiar imagem | [src/qr_encoder.py](src/qr_encoder.py) | [tests/test_qr_encoder.py](tests/test_qr_encoder.py) |
| imei-consulta | IMEI, Luhn, consultar aparelho, histórico de IMEI | [src/imei_lookup.py](src/imei_lookup.py) `fetch_imei_info_record` | [tests/test_tools_tabs_layout.py](tests/test_tools_tabs_layout.py) `test_imei_result_copy_and_incomplete_input` |
| asr-local | ASR local, modelo local, offline, streaming, Nemotron, Parakeet, threads | [src/local_asr_engine.py](src/local_asr_engine.py) | [motores e benchmark](tests/test_local_asr_engine.py), [download e instalação](tests/test_local_asr_store.py), [tarefas do painel](tests/test_local_asr_panel_jobs.py), [integração](tests/test_local_asr_ui.py), [refinamento](tests/test_live_local_refinement.py) |
| asr-benchmark-historico | histórico do benchmark persistente, benchmark_results.json, benchmark por categoria | [src/local_asr_benchmark_history.py](src/local_asr_benchmark_history.py) | [tests/test_local_asr_benchmark_history.py](tests/test_local_asr_benchmark_history.py) |
| build-release-updater | compilar, release, updater, sincronizar, publicar | [scripts/release.py](scripts/release.py) | [UPDATE.md](UPDATE.md) |
| ensaio-sync-r2 | preparar, ensaiar e promover manifesto de atualização | [scripts/sync_r2.py](scripts/sync_r2.py), [scripts/verify_real_update.py](scripts/verify_real_update.py) | [publicação](tests/test_sync_r2.py), [ensaio](tests/test_verify_real_update.py) |
| mapa-e-agentes | onde mora, mapa de módulos, contexto do agente, AGENTS | [MODULE-MAP.md](MODULE-MAP.md) | [scripts/check_module_map.py](scripts/check_module_map.py) |

## Panorama (inventário de 12/12/2026: 58 fontes, 56.732 linhas em `src/`)

- **Hotspots** (risco concentrado): `src/sig_app.py` (~19,8k, monólito de
  orquestração, classe única `SigApp`), `src/ffmpeg_tools_panel.py` (~9,4k),
  `src/video_convert_tab.py` (3.549) e `src/video_conversion.py` (2.473) —
  somam ~2/3 do código. Todo o resto tem < 1,1k linhas, exceto
  `src/local_asr_engine.py` (~2k, motores + costura + benchmark) e
  `src/local_asr_panel.py` (~1,6k, gestão e testes em duas colunas).
- **Camadas:** UI Tk só nas áreas A–B; regra nas áreas C–F sem `tkinter`;
  persistência só na área F; `sig_app.py` orquestra e reexporta, nunca
  implementa domínio.
- **Rotas críticas:** STT em lote (`sig_app.py` → `stt_clients.py` →
  `transcription_parsing.py` → `transcription_history.py`); VAD paralelo
  (`batch_execution.split_balanced` → `vad_runner` → `sig.exe --vad-worker`); Converter
  (`video_convert_tab.py` → `video_conversion.py` + `video_encoders.py` →
  `video_conversion_queue.py`); Diárias (`diarias_workflow.py` →
  `diarias_mapa.py` + `documents.py` → `pdf_printing.py`); updater
  (`sync_common.py` ↔ `updater_v2/updater.py`, paridade por teste).
- **Divergências deliberadas/conhecidas (não são erro de área):**
  `prompt_store.py`, `stt_clients.py` e `gemini_stt_client.py` falam rede fora
  da área F (documentado no código); `reporting.py` grava arquivos apesar do
  docstring dizer o contrário; `name_database.py` persiste `.txt` apesar do
  docstring citar `nomes.json`; `media_probe.py` é subutilizado (o app usa
  `stt_clients.probe_duration_ms`); `modelo_mapa.xls` é órfão (só o `.xlsx` é
  usado).
- **O que a revisão de 06/12/2026 corrigiu:** total de linhas (~46,5k →
  51.118, o número antigo já estava obsoleto); regra do Tk endurecida com
  evidência de grep; escopo do verificador delimitado (§G–§I informativas);
  script `check_module_map.py` criado; seção do AGENTS.md fundida em bloco
  único com roteador tarefa→seção.

## Regras transversais (valem para todo arquivo)

1. **Segredo nunca no código.** Chave de API é digitada pelo usuário e fica em
   `%APPDATA%\sig\settings.json`. Nada de chave em fonte, teste, log ou
   relatório.
2. **Áreas C–F = zero Tk.** Nenhum arquivo das áreas C, D, E ou F pode ter
   `import tkinter`, `from tkinter`, `import sig_app` nem `from sig_app`
   (grep da auditoria de 06/12/2026: Tk aparece só na área A + `ui_widgets.py`;
   vacinado em parte por `tests/test_modularizacao_contrato.py`). UI nova ou
   movida para C–F com import de Tk é erro de área, não exceção.
3. **Janela (área A) = UI + orquestração.** Regra testável mora no módulo dono
   (áreas C–F); `sig_app.py` só chama e reexporta (`from <modulo> import ...
   # noqa: F401`).
4. **Store (área F) só lê/escreve estado persistido.** Não contém UI nem regra
   de transcrição/FFmpeg.
5. **Prompts editáveis pertencem a `prompts/`** (`assistant_prompts.py` só
   monta as partes variáveis). **Modelos Word pertencem a `modelos/`** (não
   vão no exe — viajam ao lado dele). Não duplicar texto de prompt em código.
6. **Sem arquivo genérico.** `Utils.py`, `Helpers.py`, `Common.py` não entram:
   se a responsabilidade não cabe em uma linha, o arquivo está mal desenhado.
7. **Não editar `dist/`, artefatos gerados ou pacotes publicados** como se
   fossem fonte. `onedir` sempre; o updater é o único `onefile`. Releases só
   pelo runbook `UPDATE.md`.

## A. Janela principal e abas (UI Tk + orquestração)

| Arquivo | Porte | Responsabilidade |
|---|---:|---|
| `src/sig_app.py` | ~16,7k | Janela principal: 7 abas (`live`, `files`, `qualification`, `imei`, `ffmpeg`, `diarias`, `qrcode`), coordenação das Configurações, threads de conversão/transcrição/VAD, `main()` e bootstrap. |
| `src/ffmpeg_tools_panel.py` | ~9,4k | Aba FFmpeg: 7 ferramentas (Cortar, Extrair, Girar, Juntar, Inserir áudio, Limpar áudio, Converter) com prévia/player embutido e execução das tarefas. |
| `src/ffmpeg_task_results.py` | 339 | `FfmpegTaskTracker` e `ToolResultCard`: exibição do progresso, comandos, erros e resultados; não executa a conversão. |
| `src/ffmpeg_timelines.py` | 301 | Widgets de linha do tempo, desenho de ondas e conversão entre coordenadas e tempo; sem controle do player. |
| `src/ffmpeg_preview_player.py` | 65 | `EmbeddedMediaPlayer`: comandos MCI nativos do Windows. A orquestração e os decodificadores continuam no painel. |
| `src/ffmpeg_media_profiles.py` | 191 | Perfis imutáveis de mídia, faixa de áudio e aceleração; avisos e compatibilidade da cópia de áudio. Sem Tk, sondagem ou execução de encoder. |
| `src/ffmpeg_preview_geometry.py` | 396 | Geometria da prévia, zoom e recorte. Sem widgets ou execução do FFmpeg; nomes reexportados pelo painel. |
| `src/video_convert_tab.py` | ~3,5k | Subaba Converter Vídeos: presets, sondagem, conversão individual/lote com fallback para CPU e validação do MP4. |
| `src/transcriptions_panel.py` | 806 | Tela Transcrições: histórico de tabelas, prévia, renomear/juntar/exportar/excluir, uso de `temp/`. |
| `src/prompts_panel.py` | 433 | Aba Prompts das Configurações: listar/editar/salvar/importar/apagar e baixar o padrão do R2 (sem conhecer SigApp nem rede). |
| `src/diarias_profiles_panel.py` | 205 | Formulário/seletor/tabela dos perfis de Diárias em Configurações → Policial → Diárias. |
| `src/qrcode_history_panel.py` | 194 | Lista visual e navegação do histórico de QR Codes (só UI; persistência fora). |
| `src/local_asr_panel.py` | ~1,6k | Modal "Modelos locais" (offline/streaming): prós/contras, Baixar → Instalar → Excluir, benchmark e Aplicar recomendação (só UI; sem inferência ou rede). |

## B. Widgets reutilizáveis (sem regra de negócio)

| Arquivo | Porte | Responsabilidade |
|---|---:|---|
| `src/ui_widgets.py` | 972 | `NodeSlider`, tooltips, `PreviewIconButton`, ícones PIL/vetoriais (olho, varinha, microfones) e matemática dos sliders (`parallel_values`, `step_values`). |
| `src/ui_drain.py` | — | Orçamento da fila principal Tk e consolidação de estados intermediários por chave. |
| `src/settings_window.py` | — | Estado por abertura, navegação, estilos e tamanho da janela. |
| `src/settings_actions.py` | — | Rodapé contextual, validação e envio dos valores para `settings_store`. |
| `src/settings_advanced.py` | — | Paralelismo por núcleos físicos e edição de perfis de palavras-chave. |
| `src/settings_prompts.py` | — | Criação sob demanda do painel de prompts. |
| `src/settings_api.py` | — | Montagem dos campos, máscara e importação de chaves; não grava configurações. |
| `src/settings_models.py` | — | Seletores e atualização dos catálogos por chave ou instalação local. |
| `src/settings_police.py` | — | Sub-abas, campos de Oitiva e montagem de Diárias no primeiro acesso. |
| `src/ui_dispatch.py` | — | Tabela de mensagens da interface, descarga do log antes dos comandos e isolamento de erros por mensagem. Não agenda o próximo ciclo. |
| `src/ui_messages_activity.py` | 124 | Log, progresso, histórico, oferta de relatório, botão de pasta e término do lote na interface. |
| `src/ui_messages_live.py` | 65 | Gravação e mensagens da sessão ao vivo, inclusive resultados atrasados. |
| `src/ui_messages_assistant.py` | 243 | Resultados do assistente de texto e qualificação. |
| `src/ui_messages_documents.py` | 171 | Cópia, prévia e salvamento de documentos. |
| `src/ui_messages_tools.py` | 63 | Preferências, modelos locais, QR Code e IMEI. |
| `src/ui_messages_updates.py` | 99 | Avisos e progresso do atualizador na interface. |

## C. Regra pura — STT, texto, transcrição e áudio

| Arquivo | Porte | Responsabilidade |
|---|---:|---|
| `src/stt_clients.py` | 855 | Protocolo de cada provedor STT: URL por aba/motor, form fields, handshake e REST/WS (Alibaba, MetaMuse, Deepgram…). |
| `src/stt_provider_rules.py` | 690 | Idioma/diarização/keywords por provedor e tradução da escolha salva nos parâmetros reais da requisição. |
| `src/http_clients.py` | 558 | Transporte HTTP: `GraniteUploader` (multipart/streaming/WS) e `TextModelClient` (REST com SSE), com timeout, retry e cancelamento. |
| `src/gemini_stt_client.py` | 494 | Gemini 3.5 Transcribe: REST Files/Interactions, protocolo Live WebSocket, configuração e cancelamento. |
| `src/transcription_parsing.py` | 412 | JSON/texto cru da resposta STT → `ParsedTranscription` (texto, timestamps, palavras); sem rede. |
| `src/text_models.py` | 304 | Modelo de texto por tarefa (`selected_text_model_for`) e extração/decodificação do texto das respostas (`TextModelStream`). |
| `src/concatenated_audio.py` | 297 | WAV com silêncio PCM, agrupamento de arquivos inteiros sob limites de API e atribuição de timestamps por arquivo. |
| `src/vad_worker.py` | — | Aplica VAD (Silero/WebRTC) em WAV PCM e publica o WAV filtrado por troca atômica. |
| `src/vad_runner.py` | — | Supervisiona `--vad-worker`, pipes UTF-8, cancelamento e diagnósticos por ramo. |
| `src/vad_process.py` | — | Job Object do Windows para não deixar processos do VAD órfãos. |
| `src/reporting.py` | 237 | HTML do relatório final e da janela ao vivo a partir dos `AudioJob`. |
| `src/name_database.py` | 176 | Base de nomes: extração de maiúsculas, normalização, chave fonética e persistência em `%APPDATA%\sig\Nomes`. |
| `src/grok_stt_client.py` | 160 | Grok STT: pacing compartilhado 8 RPS, cooldown de 429, `Retry-After`, backoff e métricas. |
| `src/domain_models.py` | 151 | `AudioJob` (não-hashable — usar `id(job)` como chave), `Cancelled` e acessores do job. |
| `src/batch_errors.py` | 119 | Rótulos curtos dos erros do lote (uma linha viva por TIPO, com contagem). |
| `src/media_probe.py` | 107 | Duração de mídia: cabeçalho WAV (barato) e sonda `ffprobe`/`ffmpeg -i` (resumo antes do envio). |
| Sonda do pacote | — | `app_env.ffprobe_path` prefere `_internal/tools/ffprobe.exe`; `scripts/release.py` copia de `dist/` e `tests/test_ffprobe_distribution.py` verifica layout e integridade. |
| `src/batch_execution.py` | 85 | Futures do lote com cancelamento imediato (`cancellable_executor`, `iter_completed`) e `split_balanced` do VAD. |
| `src/batch_workflow.py` | 211 | Orquestra as etapas do lote e notifica a interface pela fila. Não cria janelas nem acessa widgets. |
| `src/batch_control.py` | 162 | Sinaliza cancelamento, encerra processos, oferece relatório parcial e calcula progresso por fase ou pipeline. Sem Tk. |
| `src/media_files.py` | 93 | Extensões/MIME suportados e detecção de tipo (`is_video_file`, `is_transcription_ready_*`). |
| `src/text_tools.py` | 80 | `ajustar_texto_oitiva`: normaliza a oitiva em linha única com `"; "` padrão (botão varinha). |
| `src/audio_io.py` | 40 | Conversão PCM ↔ WAV da captura ao vivo (só constantes e escrita). |
| `src/local_asr_engine.py` | ~1,9k | ASR 100% local em CPU: Qualcomm Parakeet P (ORT + frontend log-mel + TDT + K1/W2c), Parakeet v3/TAGARELA PT-BR/Nemotron 320/560/1120 ms (Sherpa C API), `WordStabilizer` e benchmark com recomendação. |
| `src/qualification.py` | 283 | Parsing do JSON de qualificação e formatação narrativa dos campos (idade/status). |
| `src/log_formatting.py` | 440 | Comandos FFmpeg enxutos, blocos de parâmetros e `format_bytes`/`format_duration` para o log. |

## D. FFmpeg e mídia (planners puros + execução)

| Arquivo | Porte | Responsabilidade |
|---|---:|---|
| `src/video_conversion.py` | ~2,5k | Regras do Converter (metadados, presets, estimativas, comandos FFmpeg, concorrência/threads, estatísticas) e verificação de faststart. [Contratos de mídia](docs/agents/design-ffmpeg-auditoria.md). |
| `src/smart_join_planner.py` | 361 | Plano puro do SmartJoin (porta do `SmartJoinPlanner.kt`): perfis, junções, alvo e compatibilidade. |
| `src/video_encoders.py` | 185 | Catálogo de encoders e escolha GPU/CPU → encoder concreto, com motivo. |
| `src/ffmpeg_recovery.py` | 145 | Checkpoints locais de retomada das ferramentas FFmpeg (reusa só etapas concluídas). |
| `src/smart_cut_planner.py` | 106 | Intervalos SmartCut em timestamps reais, sem arredondar borda em GOP. |
| `src/smart_insert_flac.py` | 189 | Rebaseia headers FLAC sem decodificar nem recodificar subframes. |
| `src/smart_insert_wave.py` | 102 | Monta WAV/RF64 por cópia de bytes PCM com corte por amostra. |
| `src/smart_insert_planner.py` | 89 | Plano de inserção por amostras; cópia só em áudio lossless. |
| `src/video_conversion_queue.py` | 90 | Fila adaptativa de conversão (retentativas, redução de concorrência, cancelamento). |

## E. Documentos, Diárias, QR e IMEI

| Arquivo | Porte | Responsabilidade |
|---|---:|---|
| `src/documents.py` | 1052 | DOCX a partir dos modelos Word, PDF via Word, prévia renderizada e requerimentos de Diárias. |
| `src/diarias_mapa.py` | 602 | Mapa de diária a partir de `modelo_mapa.xlsx` (células e shapes, preservando fontes/fórmulas). |
| `src/diarias_store.py` | 383 | Perfis, UFESP, holerite, escala e pasta de saída das Diárias em JSON local. |
| `src/diarias_protocolo.py` | 227 | Extrai campos dos PDFs de escala, protocolo, talão e holerite. |
| `src/diarias_workflow.py` | 221 | Nove campos obrigatórios, geração conjunta e plano de impressão (vias/ordem/duplex). |
| `src/pdf_printing.py` | 163 | Impressoras Windows e envio de PDFs ao GDI em processo isolado. |
| `src/assistant_prompts.py` | 157 | Monta as partes variáveis dos prompts (histórico, oitiva, qualificação, partes) a partir de `prompts/`. |
| `src/imei_lookup.py` | 119 | Consulta de IMEI (Luhn + API) e histórico local. |
| `src/diarias_profiles.py` | 90 | Campos e validação dos perfis de Diárias (classe/padrão, cargo, nome). |
| `src/qr_encoder.py` | 660 | Gerador de QR Code autossuficiente (Reed-Solomon, matriz, PNG/DIB para clipboard). |

## F. Estado, configuração e persistência

| Arquivo | Porte | Responsabilidade |
|---|---:|---|
| `src/prompt_store.py` | 829 | Prompts de histórico/oitiva/qualificação: slots, layout em `%APPDATA%\sig\Prompts`, `Padrao` protegido, download R2 all-or-nothing. |
| `src/providers.py` | 902 | Catálogo de provedores STT/texto, `DEFAULT_SETTINGS`, seleção atual, fallbacks e validação de chaves. |
| `src/transcription_history.py` | 457 | Histórico das transcrições em `%APPDATA%\sig\transcricoes` (um JSON por tarefa): gravar, listar, renomear, excluir, juntar, exportar; mede/limpa `temp/`. |
| `src/settings_store.py` | 459 | `settings.json`: `load_settings`, `normalize_settings`, `save_settings`, `clamp_int` (toda key nova precisa entrar no `normalize`). |
| `src/sync_common.py` | 291 | Protocolo de sincronização por arquivo com o updater (assinatura, validação, classificação). |
| `src/gemini_stt_quota.py` | 234 | Cota Gemini REST: pacing 8/min, teto local 100/dia, SQLite por chave anonimizada, backoff. |
| `src/app_env.py` | 220 | Identidade do app, caminhos (`app_base_dir`, `settings_path`), núcleos físicos e opções de paralelismo. |
| `src/qrcode_history.py` | 47 | Histórico local de QR Codes em `%APPDATA%\sig\qrcode_history.jsonl` (sem UI). |
| `src/local_asr_store.py` | 953 | Catálogo (6 modelos), download retomável (HTTP Range + SHA-256), instalação em 2 etapas, estado e GC do runtime Sherpa em `%APPDATA%\sig\asr_local` (sem UI). |
| `src/local_asr_benchmark_history.py` | 266 | Histórico do benchmark de ASR local por categoria em `benchmark_results.json` na raiz dos modelos: gravar/substituir, ler normalizado, sanitizar e validar hardware (sem UI). |

## G. Sistema, build, updater e scripts (informativa — fora do verificador)

| Arquivo | Responsabilidade |
|---|---|
| `scripts/release.py` | Comando oficial: `syntax`, `tests` (paralelo por módulo), `ui-smoke`, `preflight`, `release` (build/empacotamento paralelos), `updater-v2-test`. |
| `scripts/hidden_desktop.py` | Executor Win32 (`CreateDesktopW`, `WinSta0\SigGates`): isola janelas de testes, smoke e harness fora da tela do usuário. |
| `scripts/release_validation.py` | Gates sem abrir Tk: onedir, layout, assinatura do manifesto, updater, warnings do PyInstaller. |
| `scripts/build_dev.py` | Build de dev: PyInstaller `--clean` + achata `dist/sig/` → `dist/` plano, preservando FFmpeg/VAD. |
| `scripts/ui_smoke.py` | Smoke Tk sem rede (~2,5k linhas, ~30 `_check_*` nas 7 abas). |
| `scripts/sync_r2.py` | Prepara objetos e candidato imutáveis; só promove o manifesto assinado do ensaio aprovado, com escrita condicional. |
| `scripts/sync_prompts_r2.py` | Publica `prompts/` no bucket `prompts` (upload tudo, download só os 9 `.txt`). |
| `scripts/sync_asr_models_r2.py` | Publica os 7 modelos ASR (incluindo Parakeet v3, TAGARELA PT-BR, Parakeet PT-BR 30s e Nemotron 320 ms) + runtime Sherpa + WAV de benchmark em `asr-models/` no bucket `sig` (nunca toca `sync_manifest.json`). |
| `scripts/check_qualification_prompt.py` | Vacina: prompt REAL contra o modelo REAL; reprova regra de qualificação violada (fora do pytest — rede/GPU). |
| `scripts/check_oitiva_prompt.py` | Idem para a oitiva (quebra de linha, abertura, dado probatório). |
| `scripts/check_prompt_context.py` | Valida o contrato prefixo estático × documentos condicionais (roda no preflight). |
| `scripts/verify_real_update.py` | Testa candidato ou produção numa cópia isolada com `SigUpdater.exe`; emite recibo local do ensaio aprovado. |
| `scripts/verify_vad_frozen.py` | Compara WAVs e segmentos do worker congelado com a R0 nos dois motores e quatro níveis. |
| `scripts/measure_ui_frozen.py` | Mede log, Configurações e atraso da UI no código empacotado, em desktop oculto e sem rede. |
| `scripts/importa_icones_ocorrencia.py` | One-off: gera os PNGs dos microfones a partir de `D:/icones`. |
| `updater_v2/updater.py` | Updater transacional (~2,1k linhas): journal, rollback, lock, anti-zip-bomb, RSA-2048. |
| `updater_v2/harness.py` | Harness orientado a falha do updater (zips inválidos, diff, processo segurando). |
| `updater_v2/artifact.json` | SHA/size do `SigUpdater.exe` + `source_sha256` (gate de paridade fonte↔binário). |
| `sig.spec` | App em `onedir`; embute `assets/`+`prompts/`; exclui VAD/numpy/onnxruntime/torch (externos em `vad_deps/`). |
| `SigUpdater.spec` | Único `onefile` do projeto (não versionado). |
| `UPDATE.md` | Runbook canônico de release (ler inteiro antes de qualquer comando operacional). |

## H. Prompts, modelos e assets (informativa — fora do verificador)

| Pasta | Conteúdo |
|---|---|
| `prompts/` | 9 `.txt` da raiz (vão no pacote): `historico_system/user`, `oitiva_system/user`, `qualificacao_system/user`, `partes_system`, `partes_user_botao_detectar/historico`. `prompts_antigos/` é backup e não embarca. |
| `modelos/` | `modelo_declaracoes.docx`, `modelo_depoimento.docx`, `modelo_meios_proprios.docx`, `modelo_requerimento_inteira/meia.docx`, `modelo_mapa.xlsx` (o `.xls` é órfão — sem referência no código). Entregues ao lado do exe. |
| `assets/` | `appwin.png/.jpg` (fundo), `icon.png/.ico`, `mic_vermelho/branco/pause.png` (Ocorrência), `varinha_magica.png` (oitiva), `default_nomes.txt` (semente da base de nomes). Vão nos `datas` do `sig.spec`. |
| `dist/` | `sig.exe` + `_internal/` + `ffmpeg.exe`/`ffplay.exe` + `vad_worker.py`/`vad_deps/` — gerado, nunca fonte. |

## I. Testes e docs (informativa — fora do verificador)

`tests/` tem 142 arquivos `test_*.py` (~1,9k funções) + `updater_v2/test_*.py` (55 testes via `pytest.ini`). Grupos por prefixo: `ffmpeg*`/`ffprobe*` (14 arqs), `transcription*` (9), `diarias*` (11), `video_*` (6), `smart_join*` (4), `smart_insert*` (5), `smart_cut*` (2), `stt_*`/`keywords_*` (3), provedores (`alibaba`, `gemini_*`, `grok_*`, `deepgram`, `metamuse`, `elevenlabs`, `assemblyai` — 11), `text_*`/`deepseek_*`/`model_*` (5), `prompt*`/`assistant_*`/`check_*` (7), `local_*`/`server_progress` (7), `parallel_*`/`cpu_*`/`vad_parallel` (4), UI/log (`log_*`, `activity_*`, tooltips, `zip_progress`, `phase_counters`, `params_block`, `range_timeline`, `color_depth`, `multi_model`, `tools_tabs`, `update_check` — 13), gates (`release_*`, `validation_*`, `build_*`, `sync_*`, `updater_bootstrap` — 7), `batch_*` (3), `qr*` (3), `live_*` (3), `concatenated_*` (3), miscelânea (`join_*`, `audio_track_profiles`, `rate_and_offset`, `ready_files`, `copy_interval` — 6), `document_templates`/`pdf_printing`/`qualification_fields` (3), `magic_wand_*` (2), `api_key_*` (2), `modularizacao_contrato`/`microphone_detection` (2).

Docs vivos: `docs/agents/README.md` (roteamento), `docs/agents/validation-output.md` (contrato quiet dos gates), `docs/agents/design-*.md` (Prompts, Transcrições, workspace da Transcrição, Converter adaptativo), `docs/maintenance/refatoracao-2026-09.md` (histórico da modularização), `docs/maintenance/release-history.md` (transição Drive→R2), auditorias `smart{cut,insert,join}-audit/corrections`, `docs/validation/FFMPEG-RECOVERY-TIMESTAMPS-20261009.md`, `docs/gemini-3.5-transcribe-requisicoes.md`, `release/*.md` (designs STT/INSTALLER, não versionados).

## Anexo 1 — Camadas (dependência só aponta para baixo)

```
UI ............ sig_app.py, ffmpeg_tools_panel.py, ui_widgets.py, prompts_panel.py,
                settings_window.py, settings_models.py, settings_police.py, settings_api.py,
                settings_advanced.py, settings_prompts.py, settings_actions.py,
                ffmpeg_timelines.py, ffmpeg_preview_player.py, ffmpeg_task_results.py,
                transcriptions_panel.py, local_asr_panel.py, ui_dispatch.py, ui_messages_*.py
Orquestração .. sig_app.py (classe SigApp), vad_worker.py, batch_execution.py,
                batch_workflow.py, batch_control.py
Integrações ... stt_clients.py, gemini_stt_client.py, grok_stt_client.py, http_clients.py,
                text_models.py, imei_lookup.py
Processamento . transcription_parsing.py, log_formatting.py, documents.py,
                reporting.py, qualification.py, name_database.py, audio_io.py,
                batch_errors.py, media_probe.py, diarias_protocolo.py,
                diarias_mapa.py, local_asr_engine.py
Config ........ providers.py, settings_store.py, prompt_store.py, diarias_profiles.py,
                local_asr_store.py
Persistência .. diarias_store.py
Domínio ....... domain_models.py, ffmpeg_media_profiles.py, ffmpeg_preview_geometry.py
Ambiente ...... app_env.py
```

## Anexo 2 — Receitas rápidas

- **Adicionar/alterar provedor STT**: constantes e defaults em `providers.py`;
  form fields e transporte em `stt_clients.py`; parsing em
  `transcription_parsing.py`; regras de idioma em `stt_provider_rules.py`.
- **ASR local (offline/streaming)**: catálogo/download em `local_asr_store.py`;
  motores em `local_asr_engine.py`; modal em `local_asr_panel.py`; seletores
  REST/streaming em `providers.read_rest/streaming_transcription_servers`;
  publicação com `scripts/sync_asr_models_r2.py` (prefixo `asr-models/`).
- **Adicionar uma configuração**: chave + default em `DEFAULT_SETTINGS`
  (`providers.py`); normalização em `settings_store.normalize_settings`;
  campo na aba Configurações em `sig_app.py`.
- **Mudar padrões de CPU/GPU ou retentativas do Converter**: ver [design do
  Converter](docs/agents/design-converter-adaptativo.md).
- **Mudar formato de log de comando FFmpeg**: `log_formatting.py`.
- **Mudar texto de relatório/status**: `reporting.py`.
- **Mudar modelo Word / PDF**: `documents.py` (+ pasta `modelos/`).
- **Mudar os prompts do app** (slot, marcador, proteção do `Padrao`, download
  do R2): `prompt_store.py`; a tela em `prompts_panel.py`; a escolha e lida em
  `SigApp._prompt_ativo` (`sig_app.py`).
- **Onde está o estado da UI**: atributos de `SigApp` em `sig_app.py`; o
  estado dos jobs em `domain_models.AudioJob`; tarefas em lote em
  `ffmpeg_task_results.FfmpegTaskTracker` (reexportado pelo painel).

## Anexo 3 — Contrato de re-export (não quebrar)

`sig_app.py` mantém blocos `from <modulo> import (...)  # noqa: F401` logo após
os imports locais. Eles existem para que `from sig_app import X` continue
funcionando (testes e código histórico). São verificados por:

- `tests/test_modularizacao_contrato.py::ReexportContractTest` — o nome
  reexportado é o **mesmo objeto** do módulo de origem e não há duplicata;
- `tests/test_modularizacao_contrato.py::CamadasTest` — camadas não se
  misturam;
- `tests/test_modularizacao_contrato.py::SettingsRoundTripTest` — nenhum
  default de settings se perde.

Ao extrair código novo de `sig_app.py`, repita o padrão: mover verbatim,
adicionar re-export, rodar a suite completa.

## Histórico

- **2026-09**: modularização conservadora — `sig_app.py` de 21.838 para 13.380
  linhas; 18 módulos extraídos verbatim. Relatório em linguagem simples (o que
  mudou, vantagens, provas e pendências):
  `docs/maintenance/refatoracao-2026-09.md`.
- **2026-09**: aba Prompts — `prompt_store.py` (regra) e `prompts_panel.py`
  (tela) entram no mapa; o app lê o prompt escolhido por
  `SigApp._prompt_ativo`. Design: `docs/agents/design-aba-prompts.md`.
- **2026-12-06**: criado `MODULE-MAP.md` (raiz) no padrão do mapa do SIG
  Android, com verificador `scripts/check_module_map.py`.
- **2026-12-06**: auditoria do mapa (55 fontes, 51.118 linhas; Tk só em A–B por
  grep; §G–§I declaradas informativas) e fusão: `docs/agents/module-map.md`
  (tabela por módulo + camadas + receitas + re-export) foi absorvido por este
  arquivo como Anexos 1–3; o arquivo antigo foi removido.

## Adicionar arquivo novo

1. Escolha a área (A–F para `src/`, G–I só se for script, asset, teste ou doc).
   Se não couber em nenhuma, discuta o desenho antes.
2. Adicione a linha da tabela com o arquivo, o porte e a responsabilidade em
   uma linha (mesmo formato das tabelas acima).
3. Rode `python scripts/check_module_map.py` até dar PASS (fonte sem linha no
   mapa, ou linha sem fonte no Git, reprova) + o gate correspondente (`tests`
   cobre o contrato de camadas; `ui-smoke` cobre UI). Sem isso, regra em
   arquivo errado passa batida.
4. Se o arquivo novo for o primeiro lugar onde alguém procuraria um pedido
   comum, acrescente uma rota em [Rotas por tarefa](#rotas-por-tarefa)
   (id kebab-case estável; links relativos reais no primeiro arquivo e na
   prova).
5. Se você trocou o pedido típico de uma rota (sinônimo que não casa mais),
   ajuste a coluna "pedido/sinônimos" na mesma edição.

## Manutenção do mapa e do bloco de contexto

O bloco abaixo é o texto CURADO que o agente carrega junto do `AGENTS.md`:
curto, estável (sem data, contagem, versão ou hash) e espelhado verbatim. A
edição acontece **somente aqui**; o espelho é atualizado pelo próprio
verificador (`--sync`), que preserva BOM, fim de linha e todo o resto do
arquivo.

<!-- code-map:begin -->
Mapa: [MODULE-MAP.md](MODULE-MAP.md#rotas-por-tarefa) — leia só as ~40 linhas
iniciais (tabela de rotas), escolha a linha pelo pedido e abra o arquivo dono e
a prova no fim dela; depois busca localizada no símbolo, nunca o Markdown
inteiro. Manutenção: `python scripts/check_module_map.py` (verifica) e
`python scripts/check_module_map.py --sync` (espelha este bloco).
<!-- code-map:end -->

Mapa deliberadamente **grosso** (uma linha por arquivo). Detalhe de
comportamento mora no docstring do arquivo e nos testes, não aqui. Números de
porte são do inventário datado no Panorama — o verificador confere presença,
não linhas.

### Orçamento de contexto e busca

O mesmo `check_module_map.py` é o gate de economia de contexto (check-only,
fail-closed):

- `AGENTS.md` ≤ 5.000 bytes e prefixo estático total ≤ 8.000
  (`staticMaxBytes` em `docs/agents/prompt-context.json`);
- `.ignore` na raiz é obrigatório — sem ele a busca do harness não respeita
  gerados e binários;
- todo texto/código ≥ 200 KB **versionável** precisa estar no `.ignore` ou na
  allowlist curta de fontes próprias (`LARGE_FILE_ALLOWLIST`, hoje só os dois
  hotspots do app); `AGENTS.md`/`CLAUDE.md` fora da raiz precisam de cobertura;
- padrão do `.ignore` que não casa com nenhum arquivo **versionável** reprova.

O universo é `budget_universe` = `git ls-files` existentes + arquivos novos do
trabalho (não rastreados e não ignorados). Artefatos de build (`dist/`,
`build/`, `__pycache__/`, `*.exe`, `*.zip`) ficam de fora por dois motivos: não
existem num checkout limpo e o `.gitignore` já os exclui da busca do harness —
por isso o `.ignore` não repete esses padrões (ficariam mortos) e o gate nunca
exige um build para passar.

A cobertura é medida com `git check-ignore` num repositório scratch (o glob é do
Git, nunca reimplementado). A suíte `tests/test_context_budget.py` roda o repo
real, um checkout limpo (só versionáveis, sem artefatos) e mata as guardas por
mutação.
