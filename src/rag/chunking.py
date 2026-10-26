"""Módulo de fatiamento de documentos (Chunking) — único caminho de chunking do projeto.

Conceito-Chave para a Certificação Oracle:
- Chunk Size: Tamanho do fragmento em caracteres ou tokens.
  Se for muito grande, o contexto se dilui e perde precisão.
  Se for muito pequeno, a frase perde o sentido semântico.
- Fatiar por estrutura (seções do Markdown) mantém cada fato junto do seu título. Cortar a
  cada N caracteres separa a resposta do contexto e cola o título da seção seguinte no fim.
- Cada trecho leva um prefixo "Documento: <título> | Seção: <seção>", que ancora o
  significado do trecho tanto para o embedding quanto para o LLM que o lê depois.

Regra: um trecho por seção `##`. Seção maior que MAX_SECTION_CHARS é subdividida por
parágrafos/frases (com sobreposição), repetindo o prefixo em cada pedaço.
"""

import re
from typing import List, Optional, Tuple

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

MAX_SECTION_CHARS = 1000
SUBCHUNK_OVERLAP = 100
# Alguns documentos convertidos usam um parágrafo inteiro como cabeçalho `##`: o prefixo levaria
# o trecho todo. Acima deste tamanho o título vira um rótulo curto e o texto original vai ao corpo.
MAX_TITULO_SECAO = 100

_H1 = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
_H2 = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_CATEGORIA = re.compile(r"^\*\*Categoria:\*\*.*$", re.MULTILINE)


def get_text_splitter(
    chunk_size: int = MAX_SECTION_CHARS,
    chunk_overlap: int = SUBCHUNK_OVERLAP
) -> RecursiveCharacterTextSplitter:
    """Fatiador recursivo usado só para subdividir seções muito grandes."""
    return RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
        length_function=len
    )


def _titulo_do_documento(text: str, source_name: str) -> str:
    m = _H1.search(text)
    if m:
        return m.group(1).strip()
    return re.sub(r"\.md$", "", source_name, flags=re.IGNORECASE).replace("_", " ")


def _secoes(text: str) -> List[Tuple[str, str]]:
    """Lista [(título da seção, corpo)] a partir dos cabeçalhos `##`."""
    matches = list(_H2.finditer(text))
    secoes: List[Tuple[str, str]] = []
    if not matches:
        corpo = _H1.sub("", text, count=1).strip()
        return [("Geral", corpo)] if corpo else []

    # Texto antes do primeiro `##` (título, aviso, categoria): só vira seção se tiver conteúdo.
    preambulo = _H1.sub("", text[:matches[0].start()], count=1)
    preambulo = _CATEGORIA.sub("", preambulo)
    preambulo = "\n".join(l for l in preambulo.splitlines() if l.strip() and not l.lstrip().startswith(">"))
    if preambulo.strip():
        secoes.append(("Introdução", preambulo.strip()))

    for i, m in enumerate(matches):
        fim = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        titulo = m.group(1).strip()
        corpo = text[m.end():fim].strip()
        if len(titulo) > MAX_TITULO_SECAO:
            curto = titulo[:MAX_TITULO_SECAO].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
            corpo, titulo = f"{titulo}\n\n{corpo}".strip(), curto
        if corpo:
            secoes.append((titulo, corpo))
    return secoes


def split_document(
    text: str,
    source_name: str = "documento",
    category: Optional[str] = None,
    max_chars: int = MAX_SECTION_CHARS,
) -> List[Document]:
    """Divide um Markdown em trechos por seção `##`, com prefixo Documento/Seção e metadados."""
    titulo = _titulo_do_documento(text, source_name)

    pedacos: List[Tuple[str, str]] = []  # (seção, texto com prefixo)
    for secao, corpo in _secoes(text):
        prefixo = f"Documento: {titulo} | Seção: {secao}"
        # O prefixo conta no tamanho: o corpo só pode usar o que sobra.
        limite_corpo = max(200, max_chars - len(prefixo) - 2)
        if len(corpo) <= limite_corpo:
            partes = [corpo]
        else:
            partes = get_text_splitter(chunk_size=limite_corpo).split_text(corpo)
        for parte in partes:
            pedacos.append((secao, f"{prefixo}\n\n{parte}"))

    documents = []
    for i, (secao, conteudo) in enumerate(pedacos):
        metadata = {
            "source": source_name,
            "doc_title": titulo,
            "section": secao,
            "chunk_index": i,
            "total_chunks": len(pedacos),
        }
        if category:
            metadata["category"] = category
        documents.append(Document(page_content=conteudo, metadata=metadata))
    return documents
