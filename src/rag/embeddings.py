"""Módulo de geração de Embeddings (Representações Vetoriais).

Conceito-Chave para a Certificação Oracle:
- Um modelo de embedding converte texto em um vetor denso de números de ponto flutuante.
- Textos com significado semântico semelhante produzem vetores que apontam para direções
  próximas no espaço multidimensional (alta similaridade de cosseno).
- Modelos comuns: text-embedding-004 (Google), paraphrase-multilingual-MiniLM (local/ONNX),
  cohere.embed-multilingual-v3.0.

Modelo atual: paraphrase-multilingual-MiniLM-L12-v2 (384 dimensões, 50+ idiomas, inclusive
português), executado localmente via ONNX Runtime (fastembed): sem torch, sem rede após o
primeiro download e sem enviar texto a nenhum provedor.
"""

import math
from typing import List

from langchain_core.embeddings import Embeddings

# Nome gravado nos metadados da coleção Chroma: mudou o modelo, o índice precisa ser refeito.
EMBEDDING_MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


def _normalizar(vec) -> List[float]:
    """Norma 1: mantém cosseno = 1 - distância_L2² / 2 (usado em policy_tools)."""
    valores = [float(x) for x in vec]
    norma = math.sqrt(sum(x * x for x in valores)) or 1.0
    return [x / norma for x in valores]


class LocalMultilingualEmbeddings(Embeddings):
    """Embeddings semânticos multilíngues locais (ONNX, fastembed)."""

    model_name = EMBEDDING_MODEL_NAME

    def __init__(self):
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name=self.model_name)

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [_normalizar(v) for v in self._model.embed(list(texts))]

    def embed_query(self, text: str) -> List[float]:
        return _normalizar(next(iter(self._model.embed([text]))))


_instancia = None


def get_embedding_model() -> Embeddings:
    """Modelo de embeddings configurado (instância única por processo: o ONNX é caro de carregar)."""
    global _instancia
    if _instancia is None:
        _instancia = LocalMultilingualEmbeddings()
    return _instancia
