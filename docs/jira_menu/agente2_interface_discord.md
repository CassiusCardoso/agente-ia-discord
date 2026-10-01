# Agente 2 — Interface Discord do menu Jira

## Objetivo e escopo
Consulta de **sprint ativa** e **backlog** do Jira 100% via menu interativo no Discord (a LLM não participa).
Entradas: botão **📌 Jira** da `ACMEView` e slash command **`/jira`**. Respostas **públicas**.

Fora do escopo: cliente HTTP do Jira (`src/integrations/jira_client.py`, Agente 1), limpeza da LLM/tools.

### Arquivos sob responsabilidade
- `src/bot/jira_views.py` (novo): formatação pura, parse/build de `custom_id`, componentes (`DynamicItem`), fluxos async, slash command.
- `src/bot/ui_components.py`: botão Jira abre o menu; `create_acme_embed` ganhou `compact=False`.
- `src/bot/discord_client.py`: `CommandTree`, `/jira`, `setup_hook` (registro + sync), textos de ajuda.
- `tests/test_jira_views.py` (novo), esta documentação.

### Fluxo de navegação
```mermaid
stateDiagram-v2
    [*] --> Projetos: botão 📌 Jira / /jira (nova mensagem pública)
    Projetos --> Sprint: select de projeto
    Sprint --> Backlog: 📥 Backlog
    Backlog --> Backlog: ◀ ▶ / Todas / 10 por página
    Backlog --> Sprint: 📊 Sprint
    Sprint --> Projetos: ↩ Projetos
    Backlog --> Projetos: ↩ Projetos
    Sprint --> Sprint: 📊 Sprint (atualiza)
```
Toda navegação após a primeira mensagem **edita a mesma mensagem**.

### custom_ids
`jira:select:<0-4>` · `jira:sprint:<KEY>` · `jira:backlog:<KEY>:<page>:<10|all>` · `jira:projetos`. O botão "Abrir no Jira" é link (sem custom_id).

## Diário (etapa a etapa)
1. Leitura de `ui_components.py` e `discord_client.py` (sem `CommandTree`; botão Jira fixo em LOR). Contrato do Agente 1 conferido.
2. Criado `src/bot/jira_views.py`: funções puras (`format_issue_line`, `format_sprint`, `format_backlog_page`, `sprint_date_line`, `chunk_projects`, build/parse de custom_id) + componentes + fluxos.
3. `ui_components.py`: botão `📌 Jira` (mesmo `custom_id` `btn_acme_jira`, para mensagens já enviadas continuarem funcionando) chama `open_menu`; `create_acme_embed(compact=...)`.
4. `discord_client.py`: `app_commands.CommandTree`, `/jira`, `setup_hook` (registra DynamicItems, `add_view(ACMEView())`, sync), removido `add_view` do `on_ready`; textos de ajuda apontam para `/jira` (a LLM não responde mais Jira).
5. `tests/test_jira_views.py`: 41 testes offline (contra os dataclasses reais do Agente 1, que já existiam ao final; há fallback local se o módulo faltar).
6. Verificações: imports, criação do bot com chave LLM fake, 4 DynamicItems registrados, comando `jira` na árvore.

## Registro de decisões

**ADR-1 — DynamicItem vs View persistente fixa.** Contexto: botões precisam sobreviver a restart sem estado, e carregam parâmetros (projeto, página). Opções: (a) `View` persistente com custom_id fixo + estado em memória; (b) `DynamicItem` com parâmetros no custom_id. Decisão: (b). Motivo: `add_view` exige custom_id estático e estado em memória se perderia; DynamicItem decodifica via regex. Consequência: parâmetros limitados a 100 chars; validados pelo regex do template.

**ADR-2 — Formato do custom_id.** `jira:<ação>:<params>` separado por `:`; chave `^[A-Z][A-Z0-9]{0,9}$`, página `[0-9]{1,4}`, size `10|all`. Motivo: curto, legível, validável por regex com `fullmatch`. Custom_id fora do padrão nunca roteia (Discord mostra "interação falhou"); o select valida o valor recebido e responde erro curto (ephemeral). Dígitos Unicode são rejeitados (`[0-9]` em vez de `\d`).

**ADR-3 — Select de projetos como DynamicItem (`jira:select:<n>`).** Contexto: >25 projetos não cabem num Select e o nº de selects varia com o Jira. Opções: select fixo registrado via `add_view`; DynamicItem por índice. Decisão: DynamicItem. Motivo: nº de selects dinâmico sem registrar views variáveis.

**ADR-4 — >25 projetos.** Opções: paginação com botões; vários selects. Decisão: um select por bloco de 25 (ordenado por nome), placeholder "Projetos A–M"; máx. 5 selects (5 linhas do Discord) = 125 projetos; excedente é omitido com aviso no embed. Hoje são 17 → 1 select. Motivo: zero estado e zero cliques extras.

**ADR-5 — Defer sempre.** Toda ação faz `interaction.response.defer()` antes de chamar o Jira, depois `edit_original_response` (navegação) ou `followup.send` (entrada). Motivo: a chamada pode passar de 3 s; evita ramificar lógica por latência. Consequência: breve indicador "pensando" na entrada.

**ADR-6 — Respostas públicas.** Entradas usam `defer()` sem `ephemeral` e `followup.send` público; erros também aparecem no canal (curtos). Erros de custom_id inválido são ephemeral.

**ADR-7 — Chamada ao client via `asyncio.to_thread`.** O `JiraClient` é síncrono (`requests`). `get_jira_client()` é chamado dentro do fluxo (sob `try`) para que `JiraError` de "não configurado" vire embed de erro.

**ADR-8 — Tratamento de erros.** `JiraError` → `reason` no embed (vermelho) com botão `↩ Projetos`; qualquer outra exceção → mensagem genérica + `logger.exception`; nunca dados falsos nem detalhes internos ao usuário.

**ADR-9 — Embed compacto.** `create_acme_embed(compact=True)` remove o prefixo "ACME Consultoria |" do título (título = "Horical · Sprint 2609d") e encurta o rodapé; mantém cor e 🏢. Padrão (`compact=False`) inalterado.

**ADR-10 — Limite de 4096 em "Todas".** Reserva de 260 chars para o rodapé; adiciona linhas inteiras até caber; resto vira `[+N — ver todas no Jira](project_url)`. Com ~50 chars de título cabem ~35 issues. Se `truncated`, título e contagem usam ">500". O "Mostrando X–Y de N" fica na última linha da **descrição** (o rodapé do embed é institucional/fixo).

**ADR-11 — Botões do backlog.** Linha 0: `◀ ▶ Todas` (ou só `10 por página` no modo todas); linha 1: Sprint, Abrir no Jira, Projetos. No modo "Todas" não há ◀▶ (evita custom_ids duplicados, proibidos pelo Discord). ◀/▶ desabilitados nas pontas; a página é sempre "clampada" no handler (custom_id antigo após mudança do backlog não quebra).

**ADR-12 — Impedimento.** `is_blocked` e categoria ≠ done → 🔴 e contado separado de "em andamento". Concluída e bloqueada → ✅.

**ADR-13 — Atraso.** `today` injetável; atrasada = `today > end.date()` (data da própria sprint, sem converter fuso). Sprint sem datas omite a linha de datas.

**ADR-14 — Escape de texto do Jira.** Títulos/nomes passam por escape de `\ * _ ~ | ` [ ] < > @` para evitar injeção de links/markdown/menções. Embeds não notificam menções, mas o escape evita links falsos.

**ADR-15 — Sync de comandos: global vs servidor.** Opções: sempre global; sempre guild. Decisão: global por padrão (produção, funciona em qualquer servidor); se `DISCORD_GUILD_ID` estiver no ambiente, sync só nesse servidor (instantâneo, ideal em dev). Lido via `os.environ` (não alterei `config.py`, fora do meu escopo). Falha de sync só é logada e não derruba o bot.

**ADR-16 — Import tardio em `ui_components`.** `jira_views` importa `create_acme_embed` de `ui_components`; o botão importa `open_menu` dentro do método para evitar ciclo.

**ADR-17 — Fallback de import do client.** `jira_views` captura só `ModuleNotFoundError` do próprio `jira_client` (não mascara erro interno), definindo `JiraError` local — rede de segurança durante o desenvolvimento paralelo. Com o módulo real presente, o fallback não é usado.

## Resultados de testes
- `venv python -m pytest tests/test_jira_views.py -q` → `41 passed` (dataclasses **reais** de `src.integrations.jira_client`; client **fake** nos callbacks).
- `pytest tests/test_jira_views.py tests/test_discord_integration.py -q` → `45 passed, 1 failed`. A falha, `test_bot_intents_configured`, é **pré-existente/ambiental**: `build_discord_bot()` chama `create_agent()`, que levanta `ValueError: Nenhuma chave de LLM válida` sem `.env`. Com `GROQ_API_KEY=fake` o bot é criado e a árvore contém `/jira` e 4 DynamicItems registram.
- `python -c "import src.bot.discord_client"` → OK.
- Não testado contra Discord/Jira reais (sem token/rede).

## Pendências / pontos para outros
- **Usuário:** o bot precisa do escopo `applications.commands` no convite OAuth2 (reconvidar com `bot applications.commands` se `/jira` não aparecer). Opcional: definir `DISCORD_GUILD_ID` em dev.
- **Usuário:** primeiro `/jira` público "pensando" ~1-2 s; teste manual em servidor recomendado (botões após restart).
- **Agente 1:** UX assume `listar_projetos()` cacheado (usado para resolver o nome do projeto a cada clique) e `board_url`/`project_url` sem I/O. `JiraError.reason` é exibido literalmente — não pode conter segredos.
- Sem paginação >125 projetos (omitidos com aviso).
- `DISCORD_GUILD_ID` não consta em `src/config.py` nem `.env.example`.
