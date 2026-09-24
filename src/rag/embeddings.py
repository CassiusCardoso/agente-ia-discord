"""Módulo de geração de Embeddings (Representações Vetoriais).

Conceito-Chave para a Certificação Oracle:
- Um modelo de embedding converte texto em um vetor denso de números de ponto flutuante.
- Textos com significado semântico semelhante produzem vetores que apontam para direções
  próximas no espaço multidimensional (alta similaridade de cosseno).
- Modelos comuns: text-embedding-004 (Google), cohere.embed-multilingual-v3.0 (OCI Generative AI).
"""

from typing import Optional
from langchain_core.embeddings import Embeddings
from src.config import settings


def get_embedding_model() -> Embeddings:
    """
    Retorna o modelo de embeddings configurado.
    Por padrão utiliza text-embedding-004 do Google via langchain-google-genai.
    """
    if settings.gemini_api_key and settings.gemini_api_key != "sua_chave_gemini_aqui":
        from langchain_google_genai import GoogleGenerativeAIEmbeddings
        return GoogleGenerativeAIEmbeddings(
            model="gemini-embedding-001",
            google_api_key=settings.gemini_api_key
        )
    
    # Fallback para desenvolvimento/testes locais sem chave
    from langchain_core.embeddings import FakeEmbeddings
    return FakeEmbeddings(size=768)
