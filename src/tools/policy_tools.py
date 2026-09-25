"""Ferramenta para consulta de políticas internas da empresa ACME via RAG."""

import time
from langchain_core.tools import tool
from src.rag.vector_store import PolicyVectorStore
from src.core.metrics import metrics_collector


@tool
def consultar_politicas_internas(query: str) -> str:
    """
    Útil para consultar regras, benefícios, diretrizes, plano de carreira,
    metodologia de sprints, férias, banco de horas, cuidados com servidor e
    políticas corporativas da ACME Consultoria.
    O argumento deve ser uma pergunta ou termos de busca em português.
    """
    t0 = time.time()
    try:
        store = PolicyVectorStore()
        results = store.similarity_search(query, k=3)
        
        dur_ms = (time.time() - t0) * 1000
        if not results:
            metrics_collector.record_tool_call("consultar_politicas_internas", success=True, latency_ms=dur_ms)
            return "Nenhum documento relevante encontrado sobre esse tópico."
        
        formatted_chunks = []
        for doc in results:
            source = doc.metadata.get("source", "desconhecido")
            chunk_idx = doc.metadata.get("chunk_index", 0)
            formatted_chunks.append(f"[Fonte: {source} (trecho {chunk_idx})]:\n{doc.page_content}")
        
        metrics_collector.record_tool_call("consultar_politicas_internas", success=True, latency_ms=dur_ms)
        return "\n\n---\n\n".join(formatted_chunks)
    except Exception as e:
        dur_ms = (time.time() - t0) * 1000
        metrics_collector.record_tool_call("consultar_politicas_internas", success=False, latency_ms=dur_ms, error=str(e))
        raise
