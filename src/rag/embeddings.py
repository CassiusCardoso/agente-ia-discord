"""Módulo de geração de Embeddings (Representações Vetoriais).

Conceito-Chave para a Certificação Oracle:
- Um modelo de embedding converte texto em um vetor denso de números de ponto flutuante.
- Textos com significado semântico semelhante produzem vetores que apontam para direções
  próximas no espaço multidimensional (alta similaridade de cosseno).
- Modelos comuns: gemini-embedding-2 (Google), paraphrase-multilingual-MiniLM (local/ONNX),
  cohere.embed-multilingual-v3.0.

Provedor (EMBEDDING_PROVIDER):
- "gemini" (padrão): gemini-embedding-2 com 768 dimensões, pela API paga do Gemini (dados não
  usados para treino). O processo do bot não carrega modelo nenhum: ~150-200 MB de RAM.
- "local": paraphrase-multilingual-MiniLM-L12-v2 via fastembed/ONNX, sem rede e sem custo, mas
  ~580 MB de RAM. Usado nos testes e offline; o fastembed não vai na imagem de produção
  (instale com requirements-dev.txt).
"""

import math
import re
import time
from typing import List

from langchain_core.embeddings import Embeddings

from src.config import settings

LOCAL_MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
GEMINI_MODEL = "gemini-embedding-2"
GEMINI_DIM = 768
# Textos por chamada à API (cada um vira um Content: uma lista de strings soltas seria
# tratada como UM conteúdo com várias partes e devolveria um vetor só).
GEMINI_LOTE = 50
GEMINI_TENTATIVAS = 3

# Título do documento no prefixo que o chunking põe em cada trecho ("Documento: X | Seção: Y").
_TITULO = re.compile(r"^Documento:\s*(.+?)\s*\|")


def _normalizar(vec) -> List[float]:
    """Norma 1: mantém cosseno = 1 - distância_L2² / 2 (usado em policy_tools)."""
    valores = [float(x) for x in vec]
    norma = math.sqrt(sum(x * x for x in valores)) or 1.0
    return [x / norma for x in valores]


class LocalMultilingualEmbeddings(Embeddings):
    """Embeddings semânticos multilíngues locais (ONNX, fastembed)."""

    model_name = LOCAL_MODEL_NAME

    def __init__(self):
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name=self.model_name)

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [_normalizar(v) for v in self._model.embed(list(texts))]

    def embed_query(self, text: str) -> List[float]:
        return _normalizar(next(iter(self._model.embed([text]))))


class GeminiEmbeddings(Embeddings):
    """gemini-embedding-2 pela API paga. O modelo não aceita task_type: a tarefa vai no prefixo
    do texto (busca assimétrica: pergunta com "task: search result", documento com "title")."""

    model_name = f"{GEMINI_MODEL}@{GEMINI_DIM}"

    def __init__(self):
        from google import genai
        from google.genai import types

        if not settings.gemini_api_key:
            raise RuntimeError("EMBEDDING_PROVIDER=gemini exige GEMINI_API_KEY.")
        self._types = types
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self._config = types.EmbedContentConfig(output_dimensionality=GEMINI_DIM)

    @staticmethod
    def formatar_documento(texto: str) -> str:
        m = _TITULO.match(texto)
        return f"title: {m.group(1) if m else 'none'} | text: {texto}"

    @staticmethod
    def formatar_pergunta(texto: str) -> str:
        return f"task: search result | query: {texto}"

    def _embed(self, textos: List[str]) -> List[List[float]]:
        vetores: List[List[float]] = []
        for i in range(0, len(textos), GEMINI_LOTE):
            lote = [self._types.Content(parts=[self._types.Part(text=t)])
                    for t in textos[i:i + GEMINI_LOTE]]
            for tentativa in range(GEMINI_TENTATIVAS):
                try:
                    r = self._client.models.embed_content(
                        model=GEMINI_MODEL, contents=lote, config=self._config)
                    break
                except Exception:
                    if tentativa == GEMINI_TENTATIVAS - 1:
                        raise
                    time.sleep(2 ** tentativa)
            if len(r.embeddings) != len(lote):
                raise RuntimeError(
                    f"Gemini devolveu {len(r.embeddings)} vetores para {len(lote)} textos.")
            vetores.extend(_normalizar(e.values) for e in r.embeddings)
        return vetores

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return self._embed([self.formatar_documento(t) for t in texts])

    def embed_query(self, text: str) -> List[float]:
        return self._embed([self.formatar_pergunta(text)])[0]


_PROVEDORES = {"gemini": GeminiEmbeddings, "local": LocalMultilingualEmbeddings}
_instancias: dict = {}


def embedding_model_name() -> str:
    """Nome gravado nos metadados da coleção Chroma: mudou o modelo, o índice precisa ser refeito."""
    return _PROVEDORES[settings.embedding_provider].model_name


def get_embedding_model() -> Embeddings:
    """Modelo de embeddings configurado (instância única por processo e provedor)."""
    provedor = settings.embedding_provider
    if provedor not in _instancias:
        _instancias[provedor] = _PROVEDORES[provedor]()
    return _instancias[provedor]
