# Instrucoes permanentes do SIG Windows

Estas regras sao o contexto universal do projeto. Para localizar onde uma
funcionalidade vive, comece pela rota do mapa (bloco abaixo) em vez de varrer
`src/`; os detalhes operacionais condicionais continuam vindo do roteamento em
`docs/agents/README.md`, que e carregado sempre junto deste arquivo. Em
tarefas de entrega, o `UPDATE.md` inteiro continua obrigatorio antes de
qualquer comando operacional.

<!-- code-map:begin -->
Mapa: [MODULE-MAP.md](MODULE-MAP.md#rotas-por-tarefa) — leia só as ~40 linhas
iniciais (tabela de rotas), escolha a linha pelo pedido e abra o arquivo dono e
a prova no fim dela; depois busca localizada no símbolo, nunca o Markdown
inteiro. Manutenção: `python scripts/check_module_map.py` (verifica) e
`python scripts/check_module_map.py --sync` (espelha este bloco).
<!-- code-map:end -->

## Ownership e fontes canonicas

- Prompts editaveis pertencem a `prompts/`; `src/assistant_prompts.py` apenas os
  carrega e monta as partes variaveis. Nao duplicar o texto dos prompts em
  codigo-fonte.
- Modelos Word editaveis pertencem a `modelos/`; nao sao empacotados no
  executavel — instalacao e updates (full/diff) entregam a pasta `modelos/`
  ao lado do aplicativo.
- O codigo-fonte e o contrato de comportamento sao a fonte de verdade. Nao
  editar `dist/`, artefatos gerados ou pacotes publicados como se fossem fonte.

## Invariantes de build e distribuicao

- O SIG deve continuar em modo `onedir`; o updater independente e o unico
  componente que pode usar `onefile`.
- Uma instalacao completa precisa manter o executavel, o runtime interno, o
  updater, os binarios FFmpeg, as dependencias VAD, os prompts e os modelos.
- Atualizacoes e releases so podem seguir o runbook canonico `UPDATE.md`. Nao
  improvisar canais, pacotes, manifests, versoes ou comandos de publicacao.
- Nao publicar executaveis avulsos quando o runbook exigir um pacote ou um
  manifesto; nao apagar a compatibilidade de instalacoes antigas sem instrução
  explicita.

## Seguranca e escopo

- Nunca gravar chaves de API, chaves privadas, configuracoes locais, caches ou
  dados de usuario no codigo, em prompts, no Git ou em artefatos publicados.
- Manter mudancas limitadas ao pedido e preservar alteracoes do usuario.
- Antes de declarar uma tarefa concluida, executar a verificacao adequada ao
  escopo e reportar falhas reais; nao inventar resultados.

## Roteamento de contexto

- Sempre: este arquivo e `docs/agents/README.md` (prefixo estatico; nao
  repetir aqui o que o indice de roteamento ja cobre).
- Prompts e interface: somente os arquivos de fonte envolvidos e os testes
  relacionados.
- Build, release, sincronizacao, instalador ou updater: ler `UPDATE.md` inteiro
  antes de executar qualquer comando operacional.
- Diagnostico de migracao antiga: ler tambem
  `docs/maintenance/release-history.md`, somente quando necessario.
- Handoff: `prompt_update.txt` e apenas um ponteiro; ele nao duplica o runbook.
- Localizacao: usar `## Rotas por tarefa` do `MODULE-MAP.md` (bloco curado
  abaixo) antes de varrer `src/`.
- Skill do projeto: carregar `sig-windows` antes de agir em `build_dev.py`,
  release de atualização, repo ou DeepSeek/servidor.

## Gates canonicos

Para tarefas de entrega, os nomes dos gates sao `syntax`, `preflight`, `updater-v2-test` e
`ui-smoke`. Os comandos, versoes, caminhos, artefatos e criterios pertencem
exclusivamente a `UPDATE.md`.
