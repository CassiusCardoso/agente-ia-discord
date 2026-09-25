"""Script Executável de Inspeção e Auditoria Vetorial no ChromaDB da ACME.

Permite inspecionar a coleção vetorial, validar a dimensão dos embeddings (384 dimensões
geradas pelo all-MiniLM-L6-v2 via ONNX Runtime), realizar consultas semânticas com
exibição detalhada de similaridade de cosseno/distância Euclidiana e auditar metadados dos chunks.

Uso no terminal:
    # 1. Visão geral da coleção e auditoria dimensional
    python src/rag/inspect_vectors.py

    # 2. Busca semântica com ranking e scores
    python src/rag/inspect_vectors.py --query "qual a meta de pontos da sprint para estagiario e clt"

    # 3. Inspecionar um chunk específico e seu vetor completo
    python src/rag/inspect_vectors.py --id sprint_planning_acme.md_chunk_0

    # 4. Listar todos os chunks de uma fonte
    python src/rag/inspect_vectors.py --source informativo_scrum_acme.md

    # 5. Exportar resumo em formato JSON
    python src/rag/inspect_vectors.py --json
"""

import os
import sys
import json
import argparse
import math
from typing import List, Dict, Any, Optional

# Garantir que a raiz do repositório esteja no PYTHONPATH
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from src.rag.vector_store import PolicyVectorStore
from src.rag.embeddings import get_embedding_model


def format_header(title: str, width: int = 78) -> str:
    """Gera um cabeçalho estilizado para exibição no terminal."""
    border = "=" * width
    return f"\n{border}\n  {title}\n{border}"


def format_subheader(title: str, width: int = 78) -> str:
    """Gera um subtítulo divisor no terminal."""
    return f"\n--- {title} " + "-" * max(0, width - len(title) - 5)


def get_collection_stats(store: PolicyVectorStore) -> Dict[str, Any]:
    """Coleta estatísticas detalhadas da coleção vetorial no ChromaDB."""
    collection = store.store._collection
    count = collection.count()
    
    # Obter dados completos incluindo embeddings e metadatas
    sample_data = collection.get(
        limit=count,
        include=["metadatas", "documents", "embeddings"]
    )
    
    raw_metadatas = sample_data.get("metadatas")
    metadatas = raw_metadatas if raw_metadatas is not None else []
    
    raw_ids = sample_data.get("ids")
    ids = raw_ids if raw_ids is not None else []
    
    raw_embeddings = sample_data.get("embeddings")
    embeddings = raw_embeddings if raw_embeddings is not None else []
    
    raw_documents = sample_data.get("documents")
    documents = raw_documents if raw_documents is not None else []

    # Agrupamento por fonte
    sources_breakdown: Dict[str, Dict[str, Any]] = {}
    for i, meta in enumerate(metadatas):
        src = meta.get("source", "desconhecido") if meta else "desconhecido"
        cat = meta.get("category", "Geral") if meta else "Geral"
        if src not in sources_breakdown:
            sources_breakdown[src] = {
                "source": src,
                "category": cat,
                "chunk_count": 0,
                "chunk_ids": []
            }
        sources_breakdown[src]["chunk_count"] += 1
        sources_breakdown[src]["chunk_ids"].append(ids[i])

    # Informações de dimensão vetorial
    has_embeddings = embeddings is not None and len(embeddings) > 0
    embedding_dim = len(embeddings[0]) if has_embeddings else 0
    sample_embedding = list(map(float, embeddings[0][:8])) if has_embeddings else []

    return {
        "collection_name": store.collection_name,
        "persist_directory": os.path.abspath(store.persist_directory),
        "total_chunks": count,
        "embedding_dimension": embedding_dim,
        "embedding_model": "all-MiniLM-L6-v2 (Chroma ONNX Runtime Local)",
        "sample_vector_slice_8dim": sample_embedding,
        "sources_count": len(sources_breakdown),
        "sources": sources_breakdown
    }


def print_summary(stats: Dict[str, Any]):
    """Exibe no terminal o resumo estruturado e didático da base vetorial."""
    print(format_header("AUDITORIA VETORIAL - CHROMADB ACME (ONNX all-MiniLM-L6-v2)"))
    print(f" Coleção:            {stats['collection_name']}")
    print(f" Diretório Persistente: {stats['persist_directory']}")
    print(f" Modelo de Embeddings: {stats['embedding_model']}")
    print(f" Dimensão Vetorial:    {stats['embedding_dimension']} dimensões densas")
    print(f" Total de Chunks:      {stats['total_chunks']} fragmentos indexados")
    print(f" Total de Fontes (.md):{stats['sources_count']} documentos curados")
    
    print(format_subheader("AMOSTRA DO VETOR DENSE (8 primeiras coordenadas)"))
    slice_repr = ", ".join(f"{val:.4f}" for val in stats["sample_vector_slice_8dim"])
    print(f" Vector[0..7]: [{slice_repr}, ...]")
    print(f" Dimensão Total: {stats['embedding_dimension']} coordenadas (float32)")

    print(format_subheader("DISTRIBUIÇÃO DOS CHUNKS POR DOCUMENTO FONTE"))
    print(f" {'Fonte':<34} | {'Categoria':<30} | {'Chunks':<6}")
    print(" " + "-" * 76)
    
    sorted_sources = sorted(stats["sources"].values(), key=lambda x: x["chunk_count"], reverse=True)
    for s in sorted_sources:
        print(f" {s['source']:<34} | {s['category'][:28]:<30} | {s['chunk_count']:>5}")

    print(" " + "=" * 76)


def run_query_inspection(store: PolicyVectorStore, query: str, k: int = 4):
    """Executa consulta semântica e exibe ranking, métricas de distância/similaridade e metadados."""
    print(format_header(f"BUSCA SEMÂNTICA: \"{query}\" (Top-{k})"))
    
    # Gerar embedding da query para exibição
    ef = get_embedding_model()
    query_vector = ef.embed_query(query)
    q_norm = math.sqrt(sum(x*x for x in query_vector))
    
    print(f" Dimensão do Vetor da Pergunta: {len(query_vector)} floats (Norma L2: {q_norm:.4f})")
    print(f" Amostra do Vetor Query [0..5]:  [{', '.join(f'{x:.4f}' for x in query_vector[:6])}, ...]")

    # Busca com score (No Chroma padrão, distância Euclidiana L2 ao quadrado)
    results = store.similarity_search_with_score(query, k=k)

    if not results:
        print("\nNenhum documento encontrado para a consulta informada.")
        return

    print(format_subheader(f"RESULTADOS RANKING TOP-{len(results)}"))

    for rank, (doc, score) in enumerate(results, 1):
        source = doc.metadata.get("source", "desconhecido")
        category = doc.metadata.get("category", "Geral")
        chunk_idx = doc.metadata.get("chunk_index", 0)
        total_chunks = doc.metadata.get("total_chunks", 1)
        
        # Calcular estimativa de Similaridade Cosseno a partir da Distância L2
        # Para vetores normalizados na esfera unitária: L2^2 = 2 - 2*cos(theta) => cos = 1 - (L2^2 / 2)
        approx_cosine = max(0.0, 1.0 - (score / 2.0))

        content_preview = doc.page_content.replace("\n", " ").strip()
        if len(content_preview) > 160:
            content_preview = content_preview[:157] + "..."

        print(f"\n[#{rank}] Score L2 Distance: {score:.4f} | Cosine Similarity Est.: {approx_cosine:.2%}")
        print(f"     Fonte:     {source} (Chunk {chunk_idx + 1}/{total_chunks})")
        print(f"     Categoria: {category}")
        print(f"     Conteúdo:  \"{content_preview}\"")

    print("\n" + "=" * 78)


def inspect_single_chunk(store: PolicyVectorStore, chunk_id: str):
    """Exibe todos os detalhes, metadados, texto integral e vetor completo de um chunk específico."""
    collection = store.store._collection
    data = collection.get(
        ids=[chunk_id],
        include=["metadatas", "documents", "embeddings"]
    )

    if not data or not data.get("ids"):
        print(f"Erro: Chunk com ID '{chunk_id}' não encontrado no ChromaDB.")
        return

    doc_text = data["documents"][0]
    meta = data["metadatas"][0]
    vec = data["embeddings"][0]

    vec_norm = math.sqrt(sum(x*x for x in vec))
    vec_min = min(vec)
    vec_max = max(vec)
    vec_mean = sum(vec) / len(vec)

    print(format_header(f"DETALHES DO CHUNK: {chunk_id}"))
    print(f" Fonte:      {meta.get('source')}")
    print(f" Categoria:  {meta.get('category')}")
    print(f" Índice:     {meta.get('chunk_index')} de {meta.get('total_chunks')}")
    print(f" Tamanho:    {len(doc_text)} caracteres")
    
    print(format_subheader("ESTATÍSTICAS DO VETOR EMBEDDING (384 DIMENSÕES)"))
    print(f" Dimensão:        {len(vec)} dimensões")
    print(f" Norma Euclidiana:{vec_norm:.6f} (normalizado)")
    print(f" Valor Mínimo:    {vec_min:.6f}")
    print(f" Valor Máximo:    {vec_max:.6f}")
    print(f" Média:           {vec_mean:.6f}")
    
    print("\n Amostra de Coordenadas (16 primeiras dimensões):")
    sample_coords = [f"{x:+.4f}" for x in vec[:16]]
    print(f" [{', '.join(sample_coords)}, ...]")

    print(format_subheader("CONTEÚDO TEXTUAL COMPLETO DO CHUNK"))
    print(doc_text)
    print("=" * 78)


def list_source_chunks(store: PolicyVectorStore, source_name: str):
    """Lista todos os chunks indexados de um documento fonte específico."""
    collection = store.store._collection
    data = collection.get(
        where={"source": source_name},
        include=["metadatas", "documents"]
    )

    ids = data.get("ids") or []
    metas = data.get("metadatas") or []
    docs = data.get("documents") or []

    print(format_header(f"CHUNKS DA FONTE: {source_name} (Total: {len(ids)})"))
    if not ids:
        print(f"Nenhum chunk encontrado para a fonte '{source_name}'.")
        return

    # Ordenar por chunk_index
    items = sorted(
        zip(ids, metas, docs),
        key=lambda x: x[1].get("chunk_index", 0) if x[1] else 0
    )

    for doc_id, meta, doc_text in items:
        idx = meta.get("chunk_index", 0)
        total = meta.get("total_chunks", len(ids))
        preview = doc_text.replace("\n", " ").strip()[:100]
        print(f"[{idx+1:02d}/{total:02d}] ID: {doc_id:<32} | {preview}...")

    print("=" * 78)


def main():
    parser = argparse.ArgumentParser(
        description="Inspetor de Vetores e Auditoria do ChromaDB (ACME RAG Specialist)"
    )
    parser.add_argument(
        "--query", "-q",
        type=str,
        default=None,
        help="Pergunta para busca semântica e análise de similaridade"
    )
    parser.add_argument(
        "--k",
        type=int,
        default=4,
        help="Número de chunks retornados na busca (padrão: 4)"
    )
    parser.add_argument(
        "--id",
        type=str,
        default=None,
        help="ID de um chunk para visualização completa do vetor e metadados"
    )
    parser.add_argument(
        "--source", "-s",
        type=str,
        default=None,
        help="Nome do arquivo fonte (.md) para listar todos os seus chunks"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Exporta resumo da base vetorial em JSON"
    )
    parser.add_argument(
        "--db-dir",
        type=str,
        default="./chroma_db",
        help="Caminho do diretório de persistência do ChromaDB"
    )

    args = parser.parse_args()

    store = PolicyVectorStore(persist_directory=args.db_dir)

    if args.json:
        stats = get_collection_stats(store)
        print(json.dumps(stats, indent=2, ensure_ascii=False))
        return

    if args.query:
        run_query_inspection(store, args.query, k=args.k)
    elif args.id:
        inspect_single_chunk(store, args.id)
    elif args.source:
        list_source_chunks(store, args.source)
    else:
        stats = get_collection_stats(store)
        print_summary(stats)


if __name__ == "__main__":
    main()
