"""Módulo de fatiamento de documentos (Chunking).

Conceito-Chave para a Certificação Oracle:
- Chunk Size: Tamanho do fragmento em caracteres ou tokens.
  Se for muito grande, o contexto se dilui e perde precisão.
  Se for muito pequeno, a frase perde o sentido semântico.
- Chunk Overlap: A sobreposição entre um chunk e o próximo.
  Garante que informações localizadas nas bordas não sejam cortadas ao meio.
"""

from typing import List
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_core.documents import Document


def get_text_splitter(
    chunk_size: int = 400,
    chunk_overlap: int = 50
) -> RecursiveCharacterTextSplitter:
    """Retorna um fatiador recursivo que preserva parágrafos e frases."""
    return RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
        length_function=len
    )


def split_document(text: str, source_name: str = "documento") -> List[Document]:
    """Divide um texto em documentos menores preservando metadados."""
    splitter = get_text_splitter()
    chunks = splitter.split_text(text)
    
    documents = []
    for i, chunk in enumerate(chunks):
        doc = Document(
            page_content=chunk,
            metadata={
                "source": source_name,
                "chunk_index": i,
                "total_chunks": len(chunks)
            }
        )
        documents.append(doc)
    return documents
