"""Ferramenta para consulta de políticas internas da empresa via RAG."""

from langchain_core.tools import tool
from src.rag.vector_store import PolicyVectorStore


@tool
def consultar_politicas_internas(query: str) -> str:
    """
    Útil para consultar regras, benefícios, políticas de home office,
    férias, ajuda de custo e equipamentos da empresa XYZ.
    O argumento deve ser uma pergunta ou termos de busca em português.
    """
    store = PolicyVectorStore()
    results = store.similarity_search(query, k=2)
    
    if not results:
        return "Nenhum documento relevante encontrado sobre esse tópico."
    
    formatted_chunks = []
    for doc in results:
        source = doc.metadata.get("source", "desconhecido")
        chunk_idx = doc.metadata.get("chunk_index", 0)
        formatted_chunks.append(f"[Fonte: {source} (trecho {chunk_idx})]:\n{doc.page_content}")
    
    return "\n\n---\n\n".join(formatted_chunks)
