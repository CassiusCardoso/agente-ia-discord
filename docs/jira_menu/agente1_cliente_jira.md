# Agente 1 - Cliente Jira e limpeza do agente

## Objetivo
Substituir a consulta de Jira feita pela LLM (que montava `project = 'HORICAL'`, ignorava erros e caía em dados mock) por um cliente determinístico, tipado e fail-closed. A consulta passa a ser 100% via menu interativo no Discord (Agente 2); a LLM apenas orienta o usuário a usar `/jira`.

## Escopo
- Novo cliente síncrono `requests` para Jira Cloud REST v3.
- Remoção da tool de Jira do agente, ajuste de prompt e CLI.
- Testes offline.

## Arquivos sob responsabilidade
- Criados: `src/integrations/__init__.py`, `src/integrations/jira_client.py`, `tests/test_jira_client.py`
- Alterados: `src/agent/graph.py`, `src/agent/prompts.py`, `src/agent/cli.py`, `tests/test_agent_reasoning.py`
- Removido: `src/tools/jira_tools.py` (`git rm`)

## Diário
1. Leitura do código existente (jira_tools, graph, prompts, cli, config, metrics) e grep de referências.
2. Criado `src/integrations/jira_client.py` com o contrato exato (dataclasses, `JiraError`, `JiraClient`, `get_jira_client`).
3. Removida a tool: `graph.py` (só `consultar_politicas_internas`), `jira_tools.py` apagado. `src/tools/__init__.py` não exportava nada (sem mudança).
4. `prompts.py`: regra 3 vira orientação de uma linha para `/jira`/botão "📌 Jira"; regra 4 restrita a políticas; diretriz de respostas curtas sem tabelas Markdown. `cli.py`: exemplos trocados por perguntas de política.
5. Testes: criado `tests/test_jira_client.py`; `tests/test_agent_reasoning.py` reescrito sem Jira (+ teste de que o grafo só tem a tool de políticas e de que o prompt cita `/jira`).
6. Grep final de referências (ver Pendências).

## Registro de decisões
**D1 - Endpoint de projetos.** Contexto: listar 17 projetos. Opções: `/project` (sem paginação, deprecado) ou `/project/search` (paginado por `startAt`, `isLast`). Decisão: `/project/search`. Motivo: recomendado pela Atlassian. Consequência: loop de paginação.

**D2 - Sanitização da base_url.** Contexto: `JIRA_URL` pode vir com `/jira/...`. Opções: exigir URL limpa ou sanear. Decisão: manter `split("/jira")[0].rstrip("/")` já usado antes. Consequência: comportamento idêntico ao legado.

**D3 - Validação de chave.** Contexto: chave entra no JQL. Opções: escapar aspas ou whitelist. Decisão: regex `^[A-Z][A-Z0-9]{0,9}$` aplicada também em `board_url`/`project_url`. Motivo: whitelist é mais segura que escaping. Consequência: chaves em minúsculas são recusadas ("Projeto inválido.").

**D4 - Mapeamento de erros.** 401/403 -> sem permissão; 400/404 -> projeto não encontrado (Jira devolve 400 para JQL com projeto inexistente); demais status, JSON inválido e erros de rede -> "Jira indisponível". Consequência: um 400 por outra causa também aparece como "não encontrado"; o detalhe fica no log (sem token).

**D5 - Cache.** `time.monotonic()`, dict protegido por `threading.Lock` (o Agente 2 usa `asyncio.to_thread`). Projetos 10 min, backlog 60 s por chave; sprint ativa SEM cache (contrato só pede para os dois; dado mais "vivo"). `clear_cache()` público. Erros não são cacheados.

**D6 - Sprint ativa.** Contexto: `openSprints()` inclui sprints futuras. Decisão: pegar a primeira sprint `state == "active"` encontrada e incluir apenas issues que pertencem a ela (mesmo `id`). Consequência: issues só de sprint futura são ignoradas; sem active -> `None`. Limite de segurança de 1000 issues.

**D7 - Truncamento do backlog.** Pagina até acumular mais de 500; se passar, corta em 500 e `truncated=True`. Exatamente 500 não trunca (testado).

**D8 - Categoria de status.** Se `statusCategory.key` vier fora do conjunto esperado, assume `"new"`. Bloqueio: nome contém "IMPEDI" ou "BLOCK" (case-insensitive), independente da categoria.

**D9 - Primeiro nome.** `displayName.split()[0]`; None se ausente/vazio (privacidade e brevidade no Discord).

**D10 - Métricas.** Cada chamada HTTP (cada página) registra `jira_listar_projetos`, `jira_sprint_ativa` ou `jira_backlog` com sucesso/latência/erro curto (nunca o token).

**D11 - Remoção total da tool.** Contexto: arquitetura decidida pelo usuário (sem LLM no Jira). Opções: manter tool corrigida ou apagar. Decisão: apagar `jira_tools.py` inteiro, sem mock. Consequência: `src/bot/ui_components.py` (Agente 2) ainda a importa até ser migrado.

**D12 - Testes que dependem de LLM.** Mantidos com skip se não há `GEMINI_API_KEY`; o teste novo de "sem tool Jira" inspeciona `agent.nodes["tools"].bound.tools_by_name`.

## Resultados dos testes
Comando: `venv python -m pytest tests/test_jira_client.py tests/test_metrics.py tests/test_security.py tests/test_agent_reasoning.py -q`
Saída: `79 passed, 3 skipped, 1 warning in 10.35s`. Os 3 skips são testes do agente que exigem `GEMINI_API_KEY` válida (instanciação, ausência de tool Jira, invocação ReAct); não foram executados, logo essa verificação está pendente em ambiente com chave.

## Pendências
- Agente 2: `src/bot/ui_components.py` linhas ~89-90 ainda faz `from src.tools.jira_tools import consultar_status_jira` (o módulo não existe mais; vai quebrar até migrar para `get_jira_client()` via `asyncio.to_thread`, tratando `JiraError.reason`).
- Docs desatualizadas que citam a tool (não editadas, fora do escopo): `docs/study_notes/modulo_03_agent_architectures.md:30`, `docs/study_notes/modulo_04_latency_optimization.md:22`, `docs/roadmap_dashboard.html` (linhas 452, 526, 676).
- `tests/test_metrics.py` usa a string `consultar_status_jira` apenas como nome arbitrário; mantido.
- Rodar os 3 testes de agente com `GEMINI_API_KEY`.
- Teste contra Jira real (smoke) não realizado: tudo validado offline com session mockada.

---

## Revisão pós-entrega (sessão principal, smoke test contra o Jira real)

**Achado:** `project = INT` retornava HTTP 400 → `JiraError("Projeto não encontrado no Jira.")` para a Interprise. `INT` é palavra reservada da JQL; os testes offline não pegavam porque a resposta da API era mockada.

**ADR — Chave do projeto entre aspas na JQL**
- Contexto: chaves de projeto podem coincidir com palavras reservadas da JQL (`INT`, e potencialmente outras no futuro).
- Opções: (a) lista de palavras reservadas e aspas só nelas; (b) sempre aspas.
- Decisão: (b) — `project = "{key}"` em `sprint_ativa` e `backlog`.
- Motivo: simples e à prova de futuro; seguro porque a chave já passa pela regex `^[A-Z][A-Z0-9]{0,9}$` (não pode conter aspas).
- Consequências: teste `tests/test_jira_client.py:93` ajustado para `project = "HOR"`.

**Smoke test real (17 projetos):** todos retornam sem erro. Ex.: HOR sprint 2609d com 4 issues (HOR-186 detectado como impedimento), INT sprint 2609d com 21 issues e backlog 13, LOR 12 issues e backlog 6; DIG, LION e NUT sem sprint ativa. `HOR' OR 1=1` → "Projeto inválido.". Projeto inexistente com chave válida (`ZZZ`) retorna `None` (sem sprint) em vez de erro — aceitável porque o menu só oferece chaves reais.
