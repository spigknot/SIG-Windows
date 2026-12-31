# Otimização do SIG Windows — plano revisado

Estado: **R0 (`20261231_001`); Etapa 1 ensaiada; Etapa 2 integrada à R1 (`20261231_002`)**.
A R1 inaugura a promoção do manifesto ensaiado no canal dos clientes.
Substitui o plano anterior (Fases 0–4 com Rust) depois de 7 pareceres externos e
de medições próprias em 30/12/2026. Comandos, versões e publicação continuam
pertencendo só ao `UPDATE.md`.

## Decisão em uma frase

Corrigir dois defeitos do VAD, atacar os travamentos que foram **medidos**,
tornar a publicação ensaiável e modularizar aos poucos, tudo em Python. **Rust
sai do plano.**

## O que foi medido

PC de desenvolvimento (Xeon E5-2696 v3, 18 núcleos; app em SSD, áudios em HDD),
código em `80ba595`. São medições de poucas rodadas: valem como ordem de grandeza.
O comparativo com o Ryzen usa um roteiro separado, igual nos dois PCs.

### VAD: 16 arquivos de 180 s, Silero nível 1

| Estratégia | 1 | 4 | 8 | 16 |
|---|---:|---:|---:|---:|
| Processos (hoje) | 25,6 s | 7,5 s | 4,4 s | 3,1 s |
| Threads, uma sessão por thread | – | 8,8 s | 8,3 s | 9,2 s |
| Threads, sessão compartilhada | – | 10,1 s | 8,6 s | 8,9 s |
| `sig.exe` como worker (protótipo) | – | 7,3 s | 4,5 s | – |
| Um processo, inferência em lote | 8,1 s | – | – | – |

- Threads param em ~3x. Processos continuam escalando.
- A inferência em lote rende 3,2x com um só processo, com saída idêntica. O ganho
  depende de quantos arquivos o processo recebe e de suas durações.
- Cada processo usa ~86 MB de memória física, mas o pico de memória comprometida
  chega a ~842 MB. Com `OPENBLAS_NUM_THREADS=1` o segundo valor cai para ~67 MB.

### ASR local: 180 s de áudio, 8 threads

| Motor | Total | Dentro do ONNX Runtime | Python/NumPy |
|---|---:|---:|---:|
| Qualcomm Parakeet | 13,9 s | 94,8% | 5,2% |
| Parakeet PT-BR 30s | 15,3 s | 99,5% | 0,5% |

Mesmo eliminando todo o Python, o ganho máximo seria de ~5% e ~0,5%. Os motores
Sherpa não foram medidos; a inferência deles já é nativa.

### Interface

| Operação | Medido | Conclusão |
|---|---:|---|
| Log de atividade, por linha | 5,0 ms | **Pior travamento**: 500 linhas = 2,4 s; 2.000 = 10 s |
| Idem, medindo e rolando 1x por drenagem | 0,22 ms | 22x mais rápido |
| Atualizar a mesma linha viva | 2,2 ms | Consolidar por chave |
| Abrir Configurações | 0,74–0,84 s | Acontece toda vez |
| Abertura: `SigApp()` + primeira pintura | 1,1 + 0,7 s | 40% é construir abas ocultas; só o painel FFmpeg gasta ~0,45 s |
| Atraso da UI durante um lote (p95) | 48–50 ms | No limite da meta |
| Primeira ida a Transcrição | 0,71 s | Só 52 ms são da chamada; o resto é layout |
| Ler o histórico (83 registros) | 29 ms | Não é gargalo hoje |
| `save_settings` | 44 ms | Quase sempre em clique explícito |
| Tecla em campo de Diárias | 1–2 ms | Não é gargalo |

### Comparativo da Etapa 1 — 31/12/2026

Mesmo pacote `20261214_001` para abrir o executável e obter o worker; mesma fonte
`80ba595` para instrumentar a interface. Roteiro em SSD no Ryzen 5 PRO 4650G
(6 núcleos) e HDD no Xeon (18 núcleos). Os tempos comparam os ambientes, não
isolam o efeito do processador. Não são medições da R0.

| Medição | Ryzen | Xeon |
|---|---:|---:|
| Executável até responder, mediana das 4 reaberturas | 1,08 s | 1,75 s |
| Abas ocultas / (construção + primeira pintura), última rodada | 30% | 40% |
| 2.000 linhas, simulando uma única rolagem ao fim | 215 ms | 449 ms |
| Ler histórico com 83 / 300 / 1.000 registros | 19 / 59 / 208 ms | 18 / 52 / 204 ms |
| Diárias, maior mediana por campo | 7,4 ms | 1,6 ms |
| Salvar configurações, mediana | 5,4 ms | 50,4 ms |

O teste do log supõe que o leitor está no fim: indica potencial de ganho, não
substitui o teste de preservar a posição de quem está lendo acima. O p95 da
fila com eventos espaçados não mede o travamento de uma rajada de 2.000 linhas.

**VAD:** menor de duas rodadas por caso, oito arquivos, paralelismo padrão
(3 no Ryzen, 9 no Xeon, limitado aos arquivos disponíveis). Com uma thread de
OpenBLAS em ambos os modos, no Ryzen a inferência em lote passou de 5,60 para
3,78 s com durações iguais (1,48x), mas de 4,31 para 4,34 s com durações
variadas de 15 a 600 s (0,99x). No Xeon o caso variado foi de 5,90 para 7,78 s
(0,76x). Os 12 casos por máquina produziram WAVs idênticos à referência local.

No Ryzen, só limitar o OpenBLAS no modo atual reduziu a soma dos picos de memória
comprometida de 1.396 para 283 MB no caso variado (4,21 → 4,31 s). A soma dos
picos físicos quase não mudou: 337 → 334 MB. Não são picos simultâneos de RAM.
O Python do PATH não devolveu versão nesse PC. O roteiro usou seu próprio Python
3.11: ele não prova que o VAD do executável publicado funcione sem Python externo.

## Defeitos encontrados

1. **O VAD ignora arquivos com acento no nome** (corrigido na Etapa 0). O app
   envia UTF-8 e o worker lia o stdin na codificação do Windows: `Gravação.wav`
   "não existia" e seguia sem VAD. Com `Á` ou `Í` maiúsculos o worker morria e
   levava junto os arquivos sem acento do mesmo grupo.
2. **O VAD exigia Python 3.11 no PATH do usuário.** Corrigido na Etapa 2 com o
   interpretador embarcado, compatível com as dependências `cp311`.
3. **Erro vazio para WAV inválido.** Corrigido na Etapa 2, inclusive para EOF.
4. **O verificador podia aprovar apesar de mudanças na origem ou configurações.**
   Na Etapa 1 as comparações passaram a fazer parte da decisão de sucesso.
5. **O publicador anterior sobrescrevia os arquivos antes do manifesto.** Nesse
   intervalo, o cliente com o manifesto antigo podia receber "SHA-256 divergente".
   A Etapa 1 separa os conteúdos por hash e promove só o manifesto ensaiado.
6. **`ffprobe.exe` duplicado (201 MB)** na raiz e em `_internal/tools/`. Dois
   pontos do app só procuram na raiz: `_probe_durations` e `gemini_stt_client`.
7. **A saída ilegível do worker podia bloquear a fila.** Na Etapa 2 o leitor
   sinaliza o fim do stream em `finally` e isola o diagnóstico por ramo.
8. **O `ui-smoke` podia travar o preflight** (corrigido na Etapa 0). Ele lia as
   tarefas FFmpeg pendentes do usuário e abria "Retomar FFmpeg" no desktop oculto,
   onde ninguém responde. Agora a oferta é isolada e qualquer diálogo reprova.
9. **Oferta de retomada inútil no FFmpeg** (corrigido na Etapa 0). Falhas sem nada
   a reaproveitar, como um MP4 corrompido, viravam "Retomar FFmpeg" a cada abertura
   da aba. Só apareceria com a R0: na versão publicada a oferta nunca é chamada.
10. **Conversão de um único vídeo não reaproveita etapas ao retomar.** Recomeça do
    zero e conclui certo. O lote já pula os arquivos prontos. É melhoria, sem etapa
    definida: `_run_single_ffmpeg` não registra as etapas no checkpoint.

## Premissas do plano anterior que estavam erradas

| Eu disse | O correto |
|---|---|
| 53 chamadas a `update()`/`update_idletasks()` | 30 `update_idletasks()` e nenhum `update()` |
| `refresh_temp_usage()` trava a UI | Já roda em thread |
| Diárias trava a cada tecla | 1–2 ms por tecla |
| Pacote de ~750 MB | 950 MB no pacote, 1.042 MB instalado |
| O updater antigo instalaria o novo | O app executa o updater **recém-baixado** (`_launch_sync_update`): um updater novo estreia em todos os PCs de uma vez |
| O VAD só tinha problema de desempenho | Tinha os defeitos 1 e 2 |

## Etapas

Regra geral: **uma release por tipo de risco**. Mudança de comportamento e
refatoração nunca saem juntas. Branches curtas. Release só com pedido explícito.

### Etapa 0 — Release R0: FFmpeg pendente e acentos no VAD

- Publicar os dois commits que já estão em `main` (`3022f49` e `80ba595`, ~4.800
  linhas novas) sem carregá-los para dentro da otimização.
- Incluir o defeito 1: forçar UTF-8 em stdin/stdout/stderr de `vad_worker.py`. É pequeno
  e está em outro subsistema, então não atrapalha a atribuição de regressões.
- Teste novo: worker real, nome com acento e espaço, `PYTHONIOENCODING=cp1252`
  e sem `PYTHONUTF8`. Reprova sem a correção.
- Incluir os defeitos 8 e 9: o primeiro impediria a release de terminar, e o
  segundo estrearia com ela.

**Pronto quando:** gates do `UPDATE.md` passam e as ferramentas de vídeo foram
conferidas nos quatro ângulos de rotação e em uma retomada real.

### Etapa 1 — Ensaio de publicação e baseline (sem release)

O candidato é o manifesto schema 2 assinado, identificado pelo SHA-256 dos bytes
finais. Os caminhos locais são os mesmos. Só as URLs dos downloads mudam, para
`objects/<sha256>`. O ensaio cria objetos sem sobrescrever os existentes. O
verificador aplica o diff numa cópia e checa todos os arquivos gerenciados,
inicialização, versão de origem e configurações. A promoção exige recibo local
desse candidato a partir da versão pública e usa o ETag de produção como condição
da escrita. O recibo protege contra engano operacional; não autoriza uma release.

**Ensaio real de 31/12/2026:** R0 como destino, 1.822 arquivos, 1.787 conteúdos
distintos. A segunda preparação reaproveitou todos, sem enviar novos objetos, e
produziu o mesmo identificador. Os validadores da ponte, da versão anterior
e da R0 aceitaram o novo manifesto; a R0 não pediu downloads. A ponte é a versão
pública mais antiga do canal R2, não uma estimativa de instalações ativas.

| Origem da cópia | Downloads | Remoções | Arquivos iguais após o relançamento |
|---|---:|---:|---:|
| `20260821_013` (ponte) | 96 | 3 | 1.822/1.822 |
| `20261214_001` | 4 | 0 | 1.822/1.822 |

Ambas usaram o atualizador real, incluindo o recém-baixado no caso da ponte.
O teste dos validadores congelados foi separado do ensaio de aplicação: este
usou o downloader atual e não exercitou a espera pelo PID do aplicativo antigo.
O manifesto de produção manteve o mesmo SHA-256. Falhas de transferência,
conteúdo inválido e promoção concorrente foram simuladas sem escrever no canal
dos clientes. O procedimento de publicação está na seção 4 do `UPDATE.md`.

### Etapa 2 — Release R1: VAD sem Python externo

- `sig.exe --vad-worker`, reaproveitando `vad_worker.py`. O desvio fica no topo de
  `sig_app.py`, antes dos imports pesados e do Tk. Em desenvolvimento, usar
  `sys.executable`.
- Manter processos, o slider atual e o protocolo atual.
- Remover a busca no PATH. Não manter como reserva: seriam dois caminhos, e o
  reserva falharia justamente onde faz falta.
- `OPENBLAS_NUM_THREADS=1` no worker.
- Job Object com encerramento automático: o updater trata qualquer `sig.exe` do
  mesmo caminho como app aberto, e um worker órfão bloquearia a atualização.
- Gravar em arquivo provisório e renomear ao concluir. Fim de stream sinalizado
  em `finally`. Corrigir o defeito 3. Aviso visível quando o VAD falhar.
- Continuar entregando `vad_worker.py`, exigido por `SYNC_REQUIRED_FILES`.

Validação do build local: 24 WAVs sintéticos byte a byte idênticos à R0 nos
níveis 0–3 de Silero e WebRTC, com acentos e PATH sem Python. Um WAV truncado por
modo gerou erro não vazio. O cancelamento de dois workers congelados e a morte
forçada de um pai de teste não deixaram workers vivos. Não houve mudança do
paralelismo padrão nem medição nova no Ryzen.

**Pronto quando:** o teste real roda contra o `sig.exe` empacotado com PATH limpo,
a saída é idêntica à atual e cancelar ou fechar não deixa processo vivo.

### Etapa 3 — Release R2: fluidez, nesta ordem

**R2 (`20261231_005`).** As duas filas trabalham com orçamento
cooperativo de 12 ms e retomam em 1 ms quando há trabalho pendente. Um callback
iniciado não é interrompido. O log agrupa linhas consecutivas por cor, sem passar
por cima de outros eventos, e só acompanha o fim se o leitor já estava nele.
Configurações adia os painéis de perfis e prompts; o painel FFmpeg é montado
ao abrir a aba pela primeira vez. As demais abas principais continuam imediatas.

Medição no Xeon com `python scripts/measure_ui_frozen.py`, sem builds ou testes
concorrentes. O medidor usa Python 3.11 e código do arquivo empacotado, desktop
oculto, dados isolados e carga sintética. Não cronometra o bootloader nem um
lote de mídia real. A drenagem do log é provocada até exibir as 2.000 linhas.

| Métrica | Build local anterior | R2 local |
|---|---:|---:|
| Log, mediana de 3 | 9.813,5 ms | 319,5 ms |
| Configurações, mediana de 15 | 781,0 ms | 326,2 ms |
| Atraso sob carga, p95 | 37,4 ms | 38,8 ms |
| Atraso sob carga, p99 | 131,4 ms | 51,6 ms |

A primeira tentativa sem agrupar inserções ficou em 1.277 ms no log. O teste
de tempo de Configurações roda isolado com `SIG_UI_BENCHMARK=1` e
`python -m unittest tests.test_settings_performance`; o contrato de construção
sob demanda roda também na suíte paralela. Falta repetir a medição no Ryzen.

1. Log: medir "seguir o fim" e rolar uma vez por drenagem.
2. Consolidar `progress`, `job`, `tree_size` e `activity_line` por chave. Erros,
   conclusões, cancelamentos e trechos de texto nunca são descartados.
3. `try` por mensagem: hoje uma exceção interrompe a drenagem até o próximo tick.
4. Só então limitar o tempo por tick, com reagendamento curto se sobrar fila.
   Antes do item 1, o limite apenas esconderia o problema e atrasaria o log.
5. Mesmo cuidado na fila de `video_convert_tab.py`.
6. Configurações: perfilar e cortar trabalho repetido, preservando a correção da
   janela presa em 416x110.
7. Abertura: adiar para depois da primeira pintura o que não aparece nela, a
   começar pelo painel FFmpeg. O gatilho das abas disparou nos dois PCs. O
   `ui-smoke` e os testes precisam materializar as abas de forma explícita.

| Meta | Ryzen | Xeon | Alvo |
|---|---:|---:|---:|
| 2.000 linhas de log | 3,72 s | 9,89 s | < 0,5 s |
| Abrir Configurações, mediana | 406 ms | 823 ms | < 400 ms |
| Atraso da UI durante um lote (p95) | 13,5 ms | 47,9 ms | < 50 ms |

**Pronto quando:** as metas são atingidas no app empacotado e cada item tem um
teste que reprova sem a mudança.

### Etapa 4 — Modularização em blocos (releases M1, M2 e M3)

Um módulo por commit, sem mudança de comportamento. **Sem meta de linhas**: o
critério é ter dono claro, poucas dependências explícitas e teste próprio.

Vem depois da Etapa 3 porque a fluidez altera a fila da UI e Configurações, que
também serão extraídas. Extrair antes seria mexer duas vezes no mesmo código. Cada
bloco tem release própria, só com refatoração.

- **M1, FFmpeg (`20261231_006`):** geometria da prévia e perfis de mídia (sem Tk),
  linhas do tempo, player MCI e cartões com acompanhamento de tarefas extraídos
  em cinco módulos. O painel mantém os nomes antigos para compatibilidade.
- **M2, fila e lote (`20261231_007`):** `_poll_ui_queue` conserva o orçamento, o reagendamento
  e a rolagem. `ui_dispatch` resolve cada tupla numa tabela explícita, sem
  barramento de eventos; os handlers por domínio rodam na mesma thread Tk.
  `batch_workflow` coordena o lote e `batch_control` cuida do progresso,
  cancelamento e relatório parcial. Os dois módulos não importam Tk. O worker
  pede a exibição da pasta por `show_folder`, antes de `done`; a janela desenha
  o botão na thread Tk e só então libera os controles. O teste de integração
  em `tests/test_batch_workflow.py` força a retomada entre as duas mensagens.
- **M3, Configurações (`20261231_008`):** `open_settings` coordena sete módulos de interface.
  Cada abertura cria seu próprio estado compartilhado entre os construtores e
  o rodapé. Os seletores acompanham as chaves; Diárias e Prompts são montados
  no primeiro acesso. Em edição, Salvar grava só o perfil e mantém a janela
  aberta. A gravação geral continua em `settings_store`, sem alteração de formato.
- **Sem data:** abas, uma por vez, e STT ao vivo por último, um provedor por vez.
  Só quando houver outro motivo para mexer neles; a extração sai antes, separada
  da mudança que a motivou.

Regras:

- Não passar o `SigApp` inteiro para o módulo novo.
- Migrar os `patch` dos testes no mesmo commit e provar por mutação que ainda
  reprovam. O re-export garante o mesmo objeto, não que o `patch` continue agindo.
- Atualizar o `MODULE-MAP.md` junto.

### Etapa 5 — Release R3 (`20261231_009`): pacote menor

Quatro binários FFmpeg somam 806 MB, 85% do pacote.

1. Eliminar uma cópia do `ffprobe.exe` (−201 MB em disco), corrigindo antes o
   defeito 6. O download cai menos, porque os instaladores já são comprimidos.
2. Inventariar codecs e filtros usados e avaliar um build menor. DLLs
   compartilhadas teriam de morar em `_internal/`.
3. `ffplay.exe` (203 MB) só toca áudio (`-nodisp` nos 5 usos), mas é obrigatório
   no manifesto. Pode encolher; não pode sumir.

**Decisão do ensaio local R3:** manter FFmpeg e FFplay estáticos. As cinco
prévias usam áudio sem janela, mas também precisam de seek, atempo, leitura de
contêineres de vídeo e WAV por pipe. Um player menor exige validar esses caminhos,
latência e saída física. DLLs compartilhadas exigem manter os dois executáveis
obrigatórios da raiz compatíveis com clientes antigos, auditar dependências e
licenças e testar os encoders por hardware. Não trocar o runtime sem essas provas.

O pacote de ensaio sem a sonda duplicada, comparado à M3, passou de 995.984.957
para 785.090.107 bytes descompactado; ZIP de 424.094.622 para 336.706.373 e
instalador offline de 272.093.280 para 217.177.938. Não são tamanhos de release.
O sync preserva a raiz antiga e reutiliza a sonda interna. Para reparo manual
do ZIP reduzido é necessário o updater novo (ver `UPDATE.md`).

## Só entra com gatilho

| Item | Gatilho |
|---|---|
| Inferência em lote no VAD | Ganho ≥ 1,5x com durações variadas no PC modesto; 0,99x no ensaio, não incluir na R1 |
| Leitura do histórico em segundo plano | Passar de 100 ms no uso real; nos dois PCs ficou abaixo com 300 registros e acima com 1.000 |
| `save_settings` assíncrono | Aparecer como travamento medido fora de clique explícito |
| Espera antes de gravar em Diárias | Passar de 16 ms por tecla no PC modesto |
| PySide6 | Metas da Etapa 3 falharem por limite do Tk, ou requisito que ele não atenda |
| Atualizar o Python 3.11.0 | Release própria, depois da R1; revalidar `vad_deps` e os gates |
| Assinatura de código | Decisão de custo do usuário |

## Cortado

- **Rust no VAD:** o worker em Python resolve os defeitos sem segunda linguagem.
- **Rust no ASR:** teto de ganho de ~5%.
- **Rust no updater:** economiza ~1% do pacote e troca o mecanismo que entregaria
  a própria correção. Só reabrir com bloqueio comprovado por antivírus.
- **PyO3:** uma falha nativa derrubaria a interface.
- **Tauri:** exigiria reescrever a UI e manter Python como processo auxiliar.
- **Canal canário no app:** desproporcional por enquanto; o ensaio da Etapa 1 cobre
  o risco principal.

## Onde os pareceres divergiram

| Tema | Posições | Decisão e motivo |
|---|---|---|
| VAD em threads | ds, glm, neon e ergo sugerem; opus mediu contra | Processos: medição própria confirmou o teto de ~3x |
| `sig.exe` sem console | astra, ds e ergo alertam para stdin/stdout | Funciona, desde que se force UTF-8 |
| `save_settings` assíncrono | neon, glm e ergo incluem; opus e muse desaconselham sem prova | Fora: 44 ms em clique não paga o risco de perder dados |
| `_internal/tools/ffprobe.exe` | glm diz que não existe | Existe nos três pacotes em `release/generated`; só falta no `dist/` local |
| Commits de FFmpeg | glm levaria junto da fluidez; os demais, separados | Separados, na R0 |
| Extrair Configurações | muse adia; opus, astra e ergo aceitam com cuidados | Depois da Etapa 3, por seção |
