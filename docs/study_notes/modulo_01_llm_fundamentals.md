# Módulo 1 — Fundamentos de LLMs (Oracle Agentic AI ➔ Código)

> **Dica para o NotebookLM:** Copie ou envie este arquivo junto com os PDFs da Oracle para gerar perguntas e aprofundar seu entendimento.

---

## 1. O que a Oracle cobra no Exame

1. **Parâmetros de Inferência:**
   - **Temperature:** Controla a aleatoriedade da amostragem. 
     - Próximo de `0.0`: Determinístico, ideal para RAG, código e busca factual em políticas.
     - Próximo de `1.0`+: Criativo, gera mais variações.
   - **Top-p (Nucleus Sampling):** Seleciona apenas o menor conjunto de tokens cuja probabilidade acumulada atinge o valor $p$ (ex: 0.9).
   - **Top-k:** Limita as opções estritamente aos $k$ tokens mais prováveis a cada passo de geração.
   - **Context Window:** O limite máximo de tokens (entrada + saída) que o modelo pode processar simultaneamente.

2. **System Prompt & In-Context Learning:**
   - Definir a persona, restrições e comportamento esperado antes da mensagem do usuário.
   - Few-shot Prompting: Fornecer 1 ou mais exemplos de pergunta/resposta no prompt para orientar o formato desejado.

---

## 2. Como isso está implementado no nosso projeto

No arquivo [`src/config.py`](file:///C:/Users/UsuarioPc/source/repos/agente-discord/src/config.py):
- `default_temperature = 0.2` (baixo para evitar alucinações nas respostas corporativas).
- `max_output_tokens = 2048`.

Na fábrica [`src/core/llm_factory.py`](file:///C:/Users/UsuarioPc/source/repos/agente-discord/src/core/llm_factory.py):
- Centralizamos a injeção desses parâmetros para qualquer provedor (Gemini / Claude).
