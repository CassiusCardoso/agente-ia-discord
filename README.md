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

## 📚 Base de conhecimento (`RAG_BASE`)

O assistente consulta uma de duas bases, escolhida pela variável `RAG_BASE`. Cada uma tem documentos, índice Chroma e coleção próprios, e nunca se misturam:

| `RAG_BASE` | Documentos | Índice Chroma | Golden set |
|---|---|---|---|
| `demo` (**padrão**) | `data/demo_knowledge/` (consultoria fictícia "Vértice Tecnologia") | `chroma_db_demo/` (coleção `company_policies_demo`) | `eval/golden_set_demo.json` |
| `real` | `data/curated_knowledge/` | `chroma_db/` (coleção `company_policies`) | `eval/golden_set.json` |

A base real só é usada com `RAG_BASE=real` explícito. Para indexar a base ativa: `python scripts/ingerir_base.py` (o bot também indexa no startup). Avaliação da busca: `python scripts/eval_agent.py --modo recuperacao` (centésimos de centavo com embeddings no Gemini; grátis com `EMBEDDING_PROVIDER=local`).

**Embeddings (`EMBEDDING_PROVIDER`):** `gemini` (padrão) usa o `gemini-embedding-2` (768 dimensões) pela API paga, que não treina com os dados; o bot fica em ~150-200 MB de RAM. `local` usa o `paraphrase-multilingual-MiniLM-L12-v2` via fastembed, sem rede, mas com ~580 MB a mais; ele só vem com `pip install -r requirements-dev.txt` e é o que os testes usam.

**Trava da base real (`RAG_REAL_AUTORIZADO`):** com embeddings no Gemini, indexar a base real envia todos os documentos da empresa para a API. Por isso, `RAG_BASE=real` com `EMBEDDING_PROVIDER=gemini` só funciona com `RAG_REAL_AUTORIZADO=true`. Sem a variável, o bot sobe sem a consulta às políticas (chamados, Jira e GitHub continuam) e a tool responde que a base está indisponível.

## 🐙 GitHub Tracker (dashboard ao vivo + `/github`)

O comando `/github` (ou o botão "🐙 GitHub" do menu) responde, só para quem o abriu, com o resumo das últimas 24h e um link assinado (com expiração) para o dashboard em `/github`. Os eventos chegam por um **GitHub App** e são gravados em SQLite.

1. **Variáveis de ambiente** (veja `.env.example`): `GITHUB_OWNER`, `GITHUB_OWNER_TYPE` (`user` ou `org`), `GITHUB_TOKEN`, `GITHUB_WEBHOOK_SECRET`, `DASHBOARD_SIGNING_KEY`, `PUBLIC_BASE_URL` (se vazio, usa `RAILWAY_PUBLIC_DOMAIN`), `GITHUB_DB_PATH`, `GITHUB_DASHBOARD_TTL_MIN`, `GITHUB_RETENTION_DAYS`.
   O `GITHUB_TOKEN` só é usado para o histórico inicial ao subir o bot. Com token fine-grained esse histórico só traz atividade pública; para incluir repositórios privados use um token classic com escopo `repo`.
2. **Railway:** crie um Volume montado em `/data` (o filesystem é efêmero) e mantenha 1 réplica (o broker do SSE é em memória).
3. **GitHub App** (Settings → Developer settings → GitHub Apps → New GitHub App):
   - Homepage URL: `https://<domínio>`; Webhook URL: `https://<domínio>/webhooks/github`; Webhook secret: o mesmo `GITHUB_WEBHOOK_SECRET`.
   - OAuth, Device Flow e Callback URL: desmarcados/vazios. Private key não é necessária.
   - Repository permissions (Read-only): Actions, Contents, Issues, Metadata, Pull requests. Todo o resto em "No access".
   - Eventos: Create, Delete, Fork, Issue comment, Issues, Pull request, Pull request review, Push, Release, Repository, Star, Workflow run.
   - Instale na conta com **All repositories**: repositórios novos entram sozinhos. Confira as entregas em Advanced → Recent Deliveries.
4. **Migrar para uma organização:** troque `GITHUB_OWNER` e `GITHUB_OWNER_TYPE=org` e instale o app na org (transfira o app para a org ou peça ao owner para criar um igual seguindo o passo 3).

`scripts/register_github_webhooks.py` é a alternativa sem app (um webhook por repositório, sem cobrir repositórios novos). Serve também para remover esses webhooks: `--dry-run` para conferir, `--remove` para remover.
