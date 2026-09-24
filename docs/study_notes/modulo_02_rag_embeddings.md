# Módulo 2 — RAG, Embeddings e Bancos Vetoriais (Oracle ➔ Prática)

> **Dica para o NotebookLM:** Suba este arquivo com as apostilas da Oracle sobre RAG e OCI Search with OpenSearch / Vector DBs.

---

## 1. O que a Oracle cobra no Exame

1. **Por que usar RAG em vez de Fine-Tuning?**
   - **RAG:** Custo menor, atualização em tempo real (basta adicionar documento no banco vetorial sem retreinar), transparência com fontes citadas (*groundedness*) e menor alucinação.
   - **Fine-Tuning:** Mais caro, demorado, não serve para atualizar dados em tempo real, mas ensina estilo, tom de voz ou formato de saída específico.

2. **Chunking Strategies:**
   - **Fixed-size chunking:** Divide por número fixo de caracteres/tokens. Rápido, mas pode cortar frases no meio.
   - **Recursive Character Splitting:** Tenta quebrar por parágrafos (`\n\n`), depois linhas (`\n`), depois frases (`. `) e palavras. Preserva o significado semântico.
   - **Chunk Overlap:** Porção repetida entre chunks adjacentes para evitar perda de contexto na fronteira.

3. **Métricas de Similaridade Vetorial:**
   - **Cosine Similarity (Similaridade de Cosseno):** Mede o ângulo entre dois vetores no hiperespaço. Varia de -1 a 1 (1 = idêntico em significado). Não depende do comprimento do texto.
   - **Euclidean Distance (Distância Euclidiana / L2):** Mede a distância geométrica em linha reta.
   - **Dot Product:** Relevante quando os vetores estão normalizados.

---

## 2. Como isso está implementado no nosso projeto

No arquivo [`src/rag/chunking.py`](file:///C:/Users/UsuarioPc/source/repos/agente-discord/src/rag/chunking.py):
- Implementamos o `RecursiveCharacterTextSplitter` com `chunk_size=400` e `chunk_overlap=50`.
- Cada fragmento carrega metadados com `source` e `chunk_index`, permitindo rastreabilidade exata da resposta gerada pelo LLM.
