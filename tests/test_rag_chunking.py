from src.rag.chunking import split_document, get_text_splitter


def test_chunking_preserves_content_and_creates_overlap():
    text = (
        "A empresa XYZ adota o modelo híbrido de trabalho. "
        "Colaboradores podem fazer até 3 dias de home office por semana. "
        "A ajuda de custo mensal é de R$ 250,00 no cartão de benefícios. "
        "O período aquisitivo de férias é de 12 meses de trabalho."
    )
    docs = split_document(text, source_name="teste_politica")
    assert len(docs) > 0
    assert docs[0].metadata["source"] == "teste_politica"
    assert "chunk_index" in docs[0].metadata


MD = """# Política de Teste - Empresa X

> Aviso fictício.

**Categoria:** Políticas de Pessoas

## Como solicitar

Peça no portal com 45 dias de antecedência.

## Fracionamento

Pode dividir em 3 períodos.
"""


def test_um_trecho_por_secao_com_prefixo_documento_secao():
    docs = split_document(MD, source_name="x.md", category="Pessoas")
    assert [d.metadata["section"] for d in docs] == ["Como solicitar", "Fracionamento"]
    assert docs[0].page_content.startswith("Documento: Política de Teste - Empresa X | Seção: Como solicitar\n\n")
    assert "45 dias" in docs[0].page_content
    # o título da seção seguinte não vaza para o trecho anterior
    assert "Fracionamento" not in docs[0].page_content
    assert "3 períodos" not in docs[0].page_content
    assert docs[1].metadata["chunk_index"] == 1 and docs[1].metadata["total_chunks"] == 2
    assert docs[1].metadata["category"] == "Pessoas" and docs[1].metadata["doc_title"] == "Política de Teste - Empresa X"
    # aviso e categoria do preâmbulo não viram trecho
    assert all("Aviso fictício" not in d.page_content for d in docs)


def test_secao_grande_e_subdividida_repetindo_o_prefixo():
    corpo = "\n\n".join(f"Parágrafo {i}. " + "texto " * 40 for i in range(12))
    docs = split_document(f"# Doc\n\n## Longa\n\n{corpo}", source_name="d.md", max_chars=600)
    assert len(docs) > 1
    for d in docs:
        assert d.page_content.startswith("Documento: Doc | Seção: Longa\n\n")
        assert len(d.page_content) <= 600
        assert d.metadata["section"] == "Longa"


def test_documento_sem_secoes_vira_trecho_geral():
    docs = split_document("Texto solto sem cabeçalhos.", source_name="solto_arquivo.md")
    assert len(docs) == 1
    assert docs[0].page_content.startswith("Documento: solto arquivo | Seção: Geral")


def test_cabecalho_gigante_vira_rotulo_curto_sem_perder_texto():
    titulo = "Regra importante " + "muito longa " * 30
    docs = split_document(f"# Doc\n\n## {titulo}\n\nCorpo da regra.", source_name="d.md")
    assert len(docs) == 1
    prefixo, corpo = docs[0].page_content.split("\n\n", 1)
    assert len(prefixo) < 160 and docs[0].metadata["section"].endswith("…")
    assert titulo.strip() in corpo and "Corpo da regra." in corpo
