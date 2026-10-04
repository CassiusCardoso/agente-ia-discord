# Agente IA Discord — Assistente Autônomo & Certificação Oracle

Projeto prático para construção de um agente inteligente multimodal e multiferramentas com RAG (Retrieval-Augmented Generation), Tool Calling e persistência de estado.

## 🎯 Objetivos
1. **Prática Real:** Construir um agente capaz de consultar políticas internas da empresa e issues do Jira via Discord.
2. **Certificação Oracle:** Dominar na prática os conceitos avaliados no exame **Oracle Cloud Infrastructure (OCI) Generative AI / Agentic AI**.
3. **Estudo com NotebookLM:** Usar o NotebookLM para sintetizar os módulos do curso da Oracle em português e gerar simulados.

## 🛠️ Stack Tecnológica
- **Linguagem:** Python 3.14+
- **LLM:** Google Gemini API (gemini-2.5-flash) / Anthropic Claude
- **Orquestração de Agente:** LangChain & LangGraph (Padrão ReAct)
- **Vector Database:** ChromaDB (Local) ➔ Supabase pgvector (Cloud)
- **Interface:** Discord.py
- **Testes:** Pytest

## 🚀 Como Iniciar

1. Clone ou acesse o repositório:
   ```bash
   cd C:\Users\UsuarioPc\source\repos\agente-discord
   ```

2. Ative o ambiente virtual:
   ```powershell
   .\venv\Scripts\Activate.ps1
   ```

3. Instale as dependências:
   ```powershell
   pip install -r requirements.txt
   ```

4. Configure as variáveis de ambiente:
   ```powershell
   Copy-Item .env.example .env
   # Edite o .env inserindo sua GEMINI_API_KEY
   ```

## 🐙 GitHub Tracker (dashboard ao vivo + `/github`)

O comando `/github` (ou o botão "🐙 GitHub" do menu) responde, só para quem o abriu, com o resumo das últimas 24h e um link assinado (com expiração) para o dashboard em `/github`. Os eventos chegam por webhook e são gravados em SQLite.

1. **Variáveis de ambiente** (veja `.env.example`): `GITHUB_OWNER`, `GITHUB_OWNER_TYPE` (`user` ou `org`), `GITHUB_TOKEN`, `GITHUB_WEBHOOK_SECRET`, `DASHBOARD_SIGNING_KEY`, `PUBLIC_BASE_URL` (se vazio, usa `RAILWAY_PUBLIC_DOMAIN`), `GITHUB_DB_PATH`, `GITHUB_DASHBOARD_TTL_MIN`, `GITHUB_RETENTION_DAYS`.
2. **Railway:** crie um Volume montado em `/data` (o filesystem é efêmero) e mantenha 1 réplica (o broker do SSE é em memória).
3. **Webhooks:** conta pessoal não tem webhook de conta, só por repositório. Com o token (fine-grained, "Webhooks: read/write"):
   ```bash
   python scripts/register_github_webhooks.py --dry-run   # confere
   python scripts/register_github_webhooks.py             # cria/atualiza (idempotente)
   python scripts/register_github_webhooks.py --remove    # remove
   ```
   Rode de novo quando surgir um repositório novo.
4. **Migrar para uma organização:** troque `GITHUB_OWNER` e `GITHUB_OWNER_TYPE=org`, peça ao owner o webhook da org (`https://<domínio>/webhooks/github`, JSON, mesmo secret) e remova os webhooks por repo com `--remove`.
