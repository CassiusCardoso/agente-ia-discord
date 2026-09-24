"""Módulo de gerenciamento do Banco Vetorial (Vector Store).

Conceito-Chave para a Certificação Oracle:
- Vector Database armazena vetores de alta dimensionalidade indexados (HNSW / IVF)
  para buscas de vizinhos mais próximos (KNN - K-Nearest Neighbors).
- No OCI, o serviço equivalente é o OCI Search with OpenSearch ou pgvector no OCI PostgreSQL.
- Top-K: Número de documentos mais similares retornados na busca.
"""

import os
from typing import List, Tuple
from langchain_core.documents import Document
from langchain_chroma import Chroma
from src.rag.embeddings import get_embedding_model
from src.rag.chunking import split_document


class PolicyVectorStore:
    def __init__(self, persist_directory: str = "./chroma_db", collection_name: str = "company_policies"):
        self.persist_directory = persist_directory
        self.collection_name = collection_name
        self.embeddings = get_embedding_model()
        self._store = None

    @property
    def store(self) -> Chroma:
        if self._store is None:
            self._store = Chroma(
                collection_name=self.collection_name,
                embedding_function=self.embeddings,
                persist_directory=self.persist_directory
            )
        return self._store

    def add_documents(self, documents: List[Document]) -> List[str]:
        """Adiciona fragmentos de documentos ao banco vetorial."""
        if not documents:
            return []
        return self.store.add_documents(documents)

    def similarity_search(self, query: str, k: int = 3) -> List[Document]:
        """Busca os k fragmentos semanticamente mais próximos da pergunta."""
        return self.store.similarity_search(query, k=k)

    def similarity_search_with_score(self, query: str, k: int = 3) -> List[Tuple[Document, float]]:
        """Busca os k fragmentos mais próximos retornando a pontuação de similaridade."""
        return self.store.similarity_search_with_score(query, k=k)

    def ingest_file(self, file_path: str) -> int:
        """Lê um arquivo local, divide em chunks e indexa no banco vetorial."""
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Arquivo não encontrado: {file_path}")
        
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()

        filename = os.path.basename(file_path)
        docs = split_document(content, source_name=filename)
        self.add_documents(docs)
        return len(docs)
