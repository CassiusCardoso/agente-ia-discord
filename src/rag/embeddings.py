"""Módulo de geração de Embeddings (Representações Vetoriais).

Conceito-Chave para a Certificação Oracle:
- Um modelo de embedding converte texto em um vetor denso de números de ponto flutuante.
- Textos com significado semântico semelhante produzem vetores que apontam para direções
  próximas no espaço multidimensional (alta similaridade de cosseno).
- Modelos comuns: text-embedding-004 (Google), all-MiniLM-L6-v2 (Local/ONNX), cohere.embed-multilingual-v3.0.
"""

from typing import List
from langchain_core.embeddings import Embeddings
import chromadb.utils.embedding_functions as ef
from src.config import settings


class LocalChromaEmbeddings(Embeddings):
    """
    Embeddings semânticos locais utilizando o modelo all-MiniLM-L6-v2 do ChromaDB via ONNX Runtime.
    Garante alta fidelidade semântica, latência ultrabaixa e imunidade a falhas de cota/billing de APIs externas.
    """
    def __init__(self):
        self._ef = ef.DefaultEmbeddingFunction()

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        embeddings = self._ef(texts)
        return [list(map(float, vec)) for vec in embeddings]

    def embed_query(self, text: str) -> List[float]:
        embedding = self._ef([text])[0]
        return list(map(float, embedding))


def get_embedding_model() -> Embeddings:
    """
    Retorna o modelo de embeddings configurado.
    Utiliza LocalChromaEmbeddings (ONNX all-MiniLM-L6-v2) garantindo estabilidade
    absoluta e buscas semânticas determinísticas de alta performance.
    """
    return LocalChromaEmbeddings()
