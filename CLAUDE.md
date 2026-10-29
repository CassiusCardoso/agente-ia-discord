# agente-discord

Agente ReAct (LangGraph) corporativo no Discord, com RAG local (ChromaDB + ONNX) e Jira Cloud REST v3. Deploy: VM e2-micro no GCP (container Docker), via GitHub Actions a cada push na `main` (`docs/hospedagem_gcp/README.md`). Repo: CassiusCardoso/agente-ia-discord (`main`).

## Comandos (PowerShell, usar o venv)
- Ativar: `.\venv\Scripts\Activate.ps1`
- Bot + web: `.\venv\Scripts\python.exe -m src.bot.runner`
- So dashboard/API (sem Discord): `.\venv\Scripts\python.exe -m src.bot.web_server` (porta 8080, `/dashboard`)
- Testes: `.\venv\Scripts\python.exe -m pytest tests/ -v` (um arquivo: `tests/test_security.py`)
- Reindexar RAG: `.\venv\Scripts\python.exe -m src.rag.preprocess_acme`
- Inspecionar vetores: `-m src.rag.inspect_vectors --query "texto" --k 3`

## Estrutura (src/)
- `agent/graph.py`: grafo ReAct, thread_id isolado por usuario; `prompts.py`: persona
- `bot/`: `runner.py` (entrypoint), `discord_client.py`, `ui_components.py`, `web_server.py` (aiohttp)
- `core/`: `llm_factory.py` (Groq -> fallback Gemini), `security.py` (guardrails/PII), `metrics.py`, `cost_tracker.py`
- `rag/`: `vector_store.py`, `preprocess_acme.py`, `inspect_vectors.py`
- `tools/`: `jira_tools.py`, `policy_tools.py`
- Dados: `data/curated_knowledge/` (fonte), `chroma_db/` (indice persistido), `docs/arquitetura_rag_acme.md`

## Regras
1. Empresa e sempre "ACME Consultoria"; nunca reintroduzir "Empresa XYZ" ou templates genericos.
2. Toda entrada de usuario passa por `security_guardrails.validate_and_sanitize()` antes do LLM (jailbreak bloqueado, CPF e chaves de API mascarados).
3. Windows: scripts com emoji/acentos reconfiguram `sys.stdout`/`sys.stderr` para UTF-8 (`reconfigure(encoding="utf-8")`).
4. RAG idempotente: IDs de chunk `{filename}_chunk_{index}`; limpar por metadado `source` antes de reinserir.
5. Antes de commitar: `pytest tests/` deve passar inteiro.

## Para o agente
Respostas e codigo minimos. Nao reler arquivos inteiros: grep/ranges primeiro. Nao criar docs nao pedidos. Nao ler nem imprimir `.env`.
