"""Ferramenta para consulta de políticas internas da empresa (base ativa: RAG_BASE) via RAG.

Conceito-Chave para a Certificação Oracle:
- Tools são as "mãos" do agente: a fronteira com o mundo real. Tudo que elas devolvem
  entra no contexto do LLM, então a saída precisa ser tratada como entrada NÃO CONFIÁVEL.
- Grounding: só devolver evidência quando ela for realmente relevante (nota mínima);
  caso contrário o modelo é empurrado a "fundamentar" a resposta em lixo.
- Injeção indireta (ameaça 1) e envenenamento de memória (ameaça 3): o texto recuperado vai
  delimitado por <documentos_recuperados> e o prompt do sistema o trata como DADO.
"""

import threading
import time
from typing import List, Optional, Tuple

from langchain_core.documents import Document
from langchain_core.tools import tool

from src.agent.prompts import build_tool_description
from src.config import settings
from src.core.metrics import metrics_collector
from src.rag.vector_store import BaseRealNaoAutorizada, PolicyVectorStore

TAG_ABERTURA = "<documentos_recuperados>"
TAG_FECHAMENTO = "</documentos_recuperados>"

MSG_RAG_INDISPONIVEL = (
    "A consulta às políticas está indisponível no momento (base de conhecimento não autorizada). "
    "Oriente o colaborador a procurar o RH ou abrir um chamado."
)

MSG_SEM_DOCUMENTO = (
    "Nenhum documento relevante encontrado sobre esse tópico na base de conhecimento oficial."
)

# --- Instância única por processo (lazy) ---
# Criar PolicyVectorStore abre o Chroma e o cliente de embeddings: caro. Fazemos uma vez só.
# Tradeoff: o índice é lido no startup; reindexar exige reiniciar o processo.
_store: Optional[PolicyVectorStore] = None
_store_lock = threading.Lock()


def get_policy_store() -> PolicyVectorStore:
    """Devolve o PolicyVectorStore único do processo (double-checked locking)."""
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = PolicyVectorStore()
    return _store


def distancia_para_relevancia(distancia: float) -> float:
    """Converte a distância do Chroma em similaridade de cosseno (0-1, maior = mais relevante).

    As coleções usam space='l2' (distância euclidiana AO QUADRADO) e os embeddings
    (src/rag/embeddings.py, sempre normalizados) têm norma 1, logo: cosseno = 1 - distância / 2.
    """
    return max(0.0, min(1.0, 1.0 - distancia / 2.0))


def neutralizar_delimitadores(texto: str) -> str:
    """Impede que o texto de um documento feche (ou reabra) a tag de delimitação.

    Troca '<' e '>' das tags `documentos_recuperados` por equivalentes visuais inertes,
    ignorando maiúsculas e espaços internos (ex.: '</ DOCUMENTOS_RECUPERADOS >').
    """
    import re
    padrao = re.compile(r"<\s*(/?)\s*documentos_recuperados\s*>", re.IGNORECASE)
    return padrao.sub(lambda m: f"[{m.group(1)}documentos_recuperados]", texto)


def buscar_relevantes(query: str, k: Optional[int] = None,
                      min_relevance: Optional[float] = None) -> List[Tuple[Document, float]]:
    """Busca k trechos e mantém só os com relevância >= nota mínima (ordem decrescente)."""
    k = settings.rag_top_k if k is None else k
    minimo = settings.min_relevance() if min_relevance is None else min_relevance
    brutos = get_policy_store().similarity_search_with_score(query, k=k)
    pontuados = [(doc, distancia_para_relevancia(dist)) for doc, dist in brutos]
    return sorted([p for p in pontuados if p[1] >= minimo], key=lambda p: -p[1])


def formatar_documentos(resultados: List[Tuple[Document, float]]) -> str:
    """Monta a saída delimitada: cada trecho com índice, fonte e relevância."""
    blocos = []
    for i, (doc, score) in enumerate(resultados, start=1):
        fonte = neutralizar_delimitadores(str(doc.metadata.get("source", "desconhecido")))
        trecho = doc.metadata.get("chunk_index", 0)
        conteudo = neutralizar_delimitadores(doc.page_content)
        blocos.append(
            f"[{i}] Fonte: {fonte} (trecho {trecho}, relevância {score:.2f})\n{conteudo}"
        )
    return f"{TAG_ABERTURA}\n" + "\n\n---\n\n".join(blocos) + f"\n{TAG_FECHAMENTO}"


@tool
def consultar_politicas_internas(query: str) -> str:
    """Consulta as políticas internas da empresa (descrição definida por RAG_BASE, ver abaixo)."""
    t0 = time.time()
    try:
        resultados = buscar_relevantes(query)
    except BaseRealNaoAutorizada:
        metrics_collector.record_tool_call("consultar_politicas_internas", success=False,
                                           latency_ms=(time.time() - t0) * 1000,
                                           error="base real não autorizada")
        return MSG_RAG_INDISPONIVEL
    try:
        dur_ms = (time.time() - t0) * 1000
        metrics_collector.record_tool_call("consultar_politicas_internas", success=True, latency_ms=dur_ms)
        if not resultados:
            return MSG_SEM_DOCUMENTO
        return formatar_documentos(resultados)
    except Exception as e:
        dur_ms = (time.time() - t0) * 1000
        metrics_collector.record_tool_call("consultar_politicas_internas", success=False, latency_ms=dur_ms, error=str(e))
        raise


# Descrição da tool gerada a partir da base ativa (nome da empresa e temas vêm da config).
consultar_politicas_internas.description = build_tool_description()
