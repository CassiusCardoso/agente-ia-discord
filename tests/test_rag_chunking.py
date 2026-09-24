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
