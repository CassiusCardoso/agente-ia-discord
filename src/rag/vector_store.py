"""Módulo de gerenciamento do Banco Vetorial (Vector Store).

Conceito-Chave para a Certificação Oracle:
- Vector Database armazena vetores de alta dimensionalidade indexados (HNSW / IVF)
  para buscas de vizinhos mais próximos (KNN - K-Nearest Neighbors).
- No OCI, o serviço equivalente é o OCI Search with OpenSearch ou pgvector no OCI PostgreSQL.
- Top-K: Número de documentos mais similares retornados na busca.
"""

import os
import re
import logging
from typing import List, Tuple, Set, Optional
from langchain_core.documents import Document
from langchain_chroma import Chroma
from src.config import settings
from src.rag.embeddings import embedding_model_name, get_embedding_model
from src.rag.chunking import split_document

logger = logging.getLogger(__name__)

# Documentos e índice da base real: com embeddings no Gemini, indexar ou abrir qualquer um deles
# exige RAG_REAL_AUTORIZADO=true (settings.base_real_bloqueada()).
DIRETORIOS_REAIS = (os.path.join("data", "curated_knowledge"), os.path.join("data", "raw_policies"),
                    "base-docs-empresa")


class BaseRealNaoAutorizada(RuntimeError):
    """Uso da base real com embeddings externos sem RAG_REAL_AUTORIZADO=true."""


MSG_BASE_REAL_BLOQUEADA = (
    "Base real bloqueada: com EMBEDDING_PROVIDER=gemini, indexar ou consultar a base real envia "
    "os documentos da empresa para a API do Gemini. Defina RAG_REAL_AUTORIZADO=true só depois da "
    "autorização (ver docs/apresentacao_rh/PLANO.md), ou use RAG_BASE=demo."
)


def _dentro_de(caminho: str, base: str) -> bool:
    caminho, base = os.path.abspath(caminho), os.path.abspath(base)
    return os.path.commonpath([caminho, base]) == base


def _exigir_autorizacao_para(caminho: str) -> None:
    if settings.base_real_bloqueada() and any(_dentro_de(caminho, d) for d in DIRETORIOS_REAIS):
        raise BaseRealNaoAutorizada(MSG_BASE_REAL_BLOQUEADA)


def extract_category_from_markdown(content: str, default_category: str = "Políticas Internas") -> str:
    """Extrai o metadado de Categoria do cabeçalho do Markdown."""
    match = re.search(r"\*\*Categoria:\*\*\s*([^\n\r]+)", content)
    if match:
        return match.group(1).strip()
    return default_category


class PolicyVectorStore:
    def __init__(self, persist_directory: Optional[str] = None, collection_name: Optional[str] = None):
        # Sem argumentos, usa a base ativa (RAG_BASE): demo (padrão) ou real.
        paths = settings.rag_paths()
        self.persist_directory = persist_directory or paths["persist_directory"]
        self.collection_name = collection_name or paths["collection_name"]
        if settings.base_real_bloqueada():
            real = settings.rag_paths_de("real")
            if (os.path.abspath(self.persist_directory) == os.path.abspath(real["persist_directory"])
                    or self.collection_name == real["collection_name"]):
                raise BaseRealNaoAutorizada(MSG_BASE_REAL_BLOQUEADA)
        self.embeddings = get_embedding_model()
        self._store = None

    def _abrir_colecao(self) -> Chroma:
        return Chroma(
            collection_name=self.collection_name,
            embedding_function=self.embeddings,
            persist_directory=self.persist_directory,
            collection_metadata={"embedding_model": embedding_model_name()},
        )

    @property
    def store(self) -> Chroma:
        if self._store is None:
            self._store = self._abrir_colecao()
            self._garantir_modelo_de_embeddings()
        return self._store

    def _garantir_modelo_de_embeddings(self) -> None:
        """Vetores de modelos diferentes não são comparáveis: se a coleção foi criada com outro
        modelo (ou sem registro), ela é apagada e recriada vazia; o próximo ingest_directory
        reindexa tudo a partir dos documentos. Evita buscas silenciosamente erradas no
        chroma_db versionado e no Railway depois de trocar o modelo."""
        colecao = self._store._collection
        atual = embedding_model_name()
        modelo = (colecao.metadata or {}).get("embedding_model")
        if modelo == atual:
            return
        if colecao.count() == 0:
            colecao.modify(metadata={"embedding_model": atual})
            return
        logger.warning(
            "Coleção '%s' foi indexada com o modelo %r e o atual é %r: apagando para reindexar.",
            self.collection_name, modelo, atual,
        )
        self._store.delete_collection()
        self._store = self._abrir_colecao()

    def add_documents(self, documents: List[Document], ids: Optional[List[str]] = None) -> List[str]:
        """Adiciona fragmentos de documentos ao banco vetorial."""
        if not documents:
            return []
        return self.store.add_documents(documents, ids=ids)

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
        _exigir_autorizacao_para(file_path)

        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()

        filename = os.path.basename(file_path)
        docs = split_document(
            content, source_name=filename,
            category=extract_category_from_markdown(content),
        )
        self.add_documents(docs)
        return len(docs)

    def ingest_directory(
        self,
        dir_path: str,
        force_reload: bool = False,
        reindex_sources: Optional[List[str]] = None
    ) -> int:
        """
        Percorre recursivamente um diretório, lê todos os arquivos Markdown (.md),
        fatia por seção `##` (src/rag/chunking.py)
        preservando metadados de fonte original ('source') e categoria, e adiciona ao ChromaDB.
        
        Possui controle de duplicação para evitar reindexação desnecessária.
        Se 'force_reload' for True ou se o arquivo estiver em 'reindex_sources',
        os fragmentos antigos são removidos do ChromaDB antes de indexar os novos.
        """
        if not os.path.exists(dir_path):
            raise FileNotFoundError(f"Diretório não encontrado: {dir_path}")
        _exigir_autorizacao_para(dir_path)

        # Mecanismo de controle de duplicidade: checar fontes já indexadas
        existing_data = self.store.get(include=["metadatas"])
        indexed_sources: Set[str] = set()
        for meta in existing_data.get("metadatas", []):
            if meta and "source" in meta:
                indexed_sources.add(meta["source"])

        reindex_set = set(reindex_sources) if reindex_sources else set()
        total_new_chunks = 0
        documents_to_add: List[Document] = []
        chunk_ids: List[str] = []

        # Listar e ordenar arquivos .md
        md_files = []
        for root, _, files in os.walk(dir_path):
            for file in files:
                if file.lower().endswith(".md"):
                    md_files.append(os.path.join(root, file))
        md_files.sort()

        for file_path in md_files:
            filename = os.path.basename(file_path)
            
            should_reindex = force_reload or (filename in reindex_set)

            if filename in indexed_sources and not should_reindex:
                logger.info(f"Documento '{filename}' já indexado no ChromaDB. Ignorando reindexação.")
                continue

            if filename in indexed_sources and should_reindex:
                logger.info(f"Documento '{filename}' já indexado. Removendo fragmentos antigos para reindexação limpa...")
                self.store._collection.delete(where={"source": filename})

            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()

            category = extract_category_from_markdown(content, default_category="Políticas Corporativas")
            docs = split_document(content, source_name=filename, category=category)
            raw_chunks = docs

            for doc in docs:
                documents_to_add.append(doc)
                chunk_ids.append(f"{filename}_chunk_{doc.metadata['chunk_index']}")

            total_new_chunks += len(raw_chunks)
            logger.info(f"Preparados {len(raw_chunks)} fragmentos para '{filename}' (Categoria: {category}).")

        if documents_to_add:
            self.add_documents(documents_to_add, ids=chunk_ids)
            logger.info(f"Total de {len(documents_to_add)} novos fragmentos indexados no ChromaDB com sucesso.")

        return total_new_chunks
