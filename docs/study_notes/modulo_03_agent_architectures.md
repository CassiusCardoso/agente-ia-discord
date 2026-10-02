# Módulo 3 — Arquiteturas de Agentes & Tool Calling (Oracle ➔ Prática)

> **Dica para o NotebookLM:** Suba este arquivo com as apostilas da Oracle sobre Agent Frameworks, ReAct e Function Calling.

---

## 1. O que a Oracle cobra no Exame

1. **Padrão ReAct (Reasoning + Acting):**
   - O agente opera em um ciclo contínuo:
     - **Thought (Pensamento):** O LLM gera um raciocínio interno sobre o que precisa fazer.
     - **Action (Ação):** O LLM seleciona uma ferramenta da sua lista e formata os parâmetros em JSON.
     - **Observation (Observação):** O ambiente executa a ferramenta e retorna o dado bruto ao LLM.
     - **Final Answer (Resposta Final):** O LLM sintetiza a resposta final após obter todas as evidências.

2. **Function Calling / Tool Use:**
   - O modelo **não** executa código no sistema diretamente (por isolamento e segurança).
   - O runtime fornece uma especificação no formato JSON Schema.
   - O modelo retorna uma estrutura semântica contendo `name` e `arguments`.

3. **Gerenciamento de Memória & Estado (State Management):**
   - **Stateless LLM:** LLMs nativamente não têm memória entre requisições.
   - **Conversation History:** O histórico precisa ser injetado a cada novo turno.
   - **Thread Checkpoint:** No LangGraph, cada conversa é associada a um `thread_id` exclusivo, preservando o estado do grafo.

---

## 2. Como isso está implementado no nosso projeto

- Ferramenta registrada via `@tool` em [`src/tools/policy_tools.py`](file:///C:/Users/UsuarioPc/source/repos/agente-discord/src/tools/policy_tools.py) (`consultar_politicas_internas`, RAG sobre as políticas da ACME).
- **Jira fora do loop do agente:** a consulta de sprint/backlog saiu do Tool Use e virou um menu interativo determinístico no Discord (`/jira`), implementado em [`src/integrations/jira_client.py`](file:///C:/Users/UsuarioPc/source/repos/agente-discord/src/integrations/jira_client.py) e [`src/bot/jira_views.py`](file:///C:/Users/UsuarioPc/source/repos/agente-discord/src/bot/jira_views.py). Motivo: quando as opções são finitas e conhecidas (lista de projetos), a UI elimina a inferência de argumentos pelo LLM — que errava o nome do projeto (`HORICAL` em vez de `HOR`). Decisões em `docs/jira_menu/`.
- Grafo ReAct compilado com memória no arquivo [`src/agent/graph.py`](file:///C:/Users/UsuarioPc/source/repos/agente-discord/src/agent/graph.py) usando `create_react_agent` e `MemorySaver`.
