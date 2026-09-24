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
