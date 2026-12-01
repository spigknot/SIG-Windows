# Converter: padrões e recuperação adaptativa

O modo Automático usa conversão direta para um vídeo curto, por trechos para uma recodificação longa (30 s por trecho recomendado) e por arquivos quando há ao menos dois vídeos válidos. A recomendação se ajusta ao encoder e à máquina. A UI distingue o padrão do valor efetivamente aplicado; o usuário pode desligar a escolha automática, escolher de 1 a 64 processos e alterar separadamente as threads de entrada, saída e filtro. Campo vazio segue o SIG; `0` no diálogo de threads deixa o FFmpeg decidir. As opções manuais não são regravadas pela recuperação.

## Referência do benchmark

O teste de `final.mp4` foi feito com H.264, Xeon 18c/36t e RTX 3060 Ti, sobretudo no perfil Compartilhar. Nesse equipamento:

| Modo | NVIDIA NVENC | CPU libx264 |
|---|---|---|
| Direto | Automático do FFmpeg | Automático do FFmpeg |
| Trechos (padrão) | 4 processos (decoder/encoder/filtro: 4/—/4) | 6 processos (6/6/1) |
| Arquivos (padrão) | Até 5 (auto/—/auto com 5; 8/—/4 com 2) | Até 2 (18/18/auto com 2) |
| Paralelismo alto escolhido manualmente | Com 10: 8/—/1 por trechos; 12/—/1 por arquivos | Orçamento reduzido por processo, conforme concorrência |

São pontos de partida, não limites medidos nem ganhos garantidos. NVENC teve ganhos próximos entre 4 e 10 trechos, com custo maior de memória a 10; por arquivos, 10 foi rápido no teste de 480p mas não foi promovido a padrão. O ponto do x264 com 2 arquivos teve bom resultado na grade e menos memória que 6; a vantagem exata variou por rodada. No modo direto, forçar threads perdeu para o automático em medições repetidas. QSV e AMF não foram calibrados: partem de até dois processos. O x265 tem limite próprio de 15 threads no encoder (18 falhou com erro de `frameNumThreads`). A saída de GPU não recebe `-threads` de encoder; cópia de vídeo não recebe ajuste de threads de vídeo.

## Recuperação durante a conversão

- A fila mantém no máximo o limite atual em execução. Se a falha indicar falta de memória, sessão, recursos ou erro do encoder de hardware, devolve somente aquele arquivo/trecho ao fim da fila e reduz o limite. Falhas da mesma leva não reduzem repetidamente o limite. Até duas novas tentativas; a última, quando necessária, roda isoladamente. As tentativas isoladas de recuperação limitam threads; os itens concluídos não voltam à fila.
- Em lote por arquivos, se uma tentativa isolada ainda tiver erro de GPU e houver encoder CPU compatível, o arquivo pode ser concluído na CPU. No modo por trechos, o SIG tenta recuperar com o mesmo encoder e concatena na ordem da divisão. Se um trecho não puder ser recuperado, a alternativa é converter o vídeo inteiro em modo direto, não misturar trechos produzidos por encoders diferentes.
- Entrada inválida, destino sem permissão ou disco cheio não motivam retentativas de concorrência. O FFmpeg escreve no estágio e a saída só é publicada após validação. Cancelamento não volta à fila; resultados já publicados são preservados.
