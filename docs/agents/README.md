# Roteamento de contexto do agente

Este arquivo e estavel e curto. Ele define quando abrir documentos condicionais;
nao repete comandos, versoes, hashes, caminhos de maquina ou estado de release.

## Sempre carregar

1. `AGENTS.md`
2. Este arquivo

Localizar onde uma funcionalidade vive **nao** exige carregar mais nada: comece
pelo bloco curado do `AGENTS.md` e pela rota correspondente em
[`MODULE-MAP.md`](../../MODULE-MAP.md#rotas-por-tarefa).

## Carregar somente quando a tarefa exigir

| Tarefa | Fonte adicional | Regra |
| --- | --- | --- |
| Alterar codigo, UI, prompts ou testes | arquivos de fonte envolvidos e testes relacionados | So a rota do mapa, o arquivo dono e o teste; nao carregar o runbook de release sem necessidade |
| Localizar onde uma funcionalidade vive, criar modulo ou mover codigo | [`MODULE-MAP.md`](../../MODULE-MAP.md#rotas-por-tarefa) | Ler so a tabela de rotas e o arquivo dono antes de duplicar logica ou extrair codigo de `sig_app.py` |
| Compilar, publicar, sincronizar, gerar instalador ou atualizar | `UPDATE.md` | Ler o runbook completo antes de executar comandos |
| Auditar ou ajustar saída de testes, build e publicação | `docs/agents/validation-output.md` | Usar o contrato quiet e manter diagnóstico completo em log |
| Diagnosticar migracao de instalacao antiga | `docs/maintenance/release-history.md` | Abrir somente quando o caso depender da transicao historica |
| Preparar handoff de release | `prompt_update.txt` | Usar apenas como ponteiro para as fontes canonicas |
| Mudar a estrutura de arquivos, abas, scripts ou contratos | [`MODULE-MAP.md`](../../MODULE-MAP.md#adicionar-arquivo-novo) | Atualizar o mapa e o espelho (`--sync`) no mesmo commit |
| Economia de contexto, busca do agente, `.ignore` | [`MODULE-MAP.md`](../../MODULE-MAP.md#manutenção-do-mapa-e-do-bloco-de-contexto) | `python scripts/check_module_map.py` reprova `AGENTS.md` > 5.000 B, prefixo estático > 8.000 B, `.ignore` ausente, arquivo grande fora da allowlist e padrão morto |
| Alterar `prompts/qualificacao_system.txt` | `scripts/check_qualification_prompt.py` | Rodar antes de fechar a alteracao: chama o modelo de verdade e reprova se o prompt deixar de cumprir uma regra |
| Alterar `prompts/oitiva_system.txt` | `scripts/check_oitiva_prompt.py` | Rodar antes de fechar a alteracao: chama o modelo de verdade e reprova quebra de linha, abertura/regras violadas ou dado probatorio perdido |
| Alterar prompts e publicar no bucket `prompts` | `docs/agents/design-aba-prompts.md` | Editar `prompts/` e publicar com o script de sincronizacao descrito no documento; os arquivos privados ficam fora do Git |

## Regra de cache

O prefixo universal deve conter somente invariantes e roteamento. Conteudo
condicional deve ser acrescentado depois da selecao da tarefa. Nao copiar uma
segunda versao de um procedimento para outro arquivo.
