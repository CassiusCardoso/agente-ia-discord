"""RAG_BASE: a base fictícia (demo) nunca pode devolver trecho da base real."""

import os

import pytest

from src.config import Settings
from src.rag.vector_store import PolicyVectorStore

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMO_DIR = os.path.join(RAIZ, "data", "demo_knowledge")
REAL_DIR = os.path.join(RAIZ, "data", "curated_knowledge")


def _md(d):
    return sorted(f for f in os.listdir(d) if f.endswith(".md")) if os.path.isdir(d) else []


def test_padrao_e_demo(monkeypatch):
    monkeypatch.delenv("RAG_BASE", raising=False)
    assert Settings(_env_file=None).rag_base == "demo"


def test_valor_invalido_e_rejeitado(monkeypatch):
    monkeypatch.setenv("RAG_BASE", "producao")
    with pytest.raises(Exception):
        Settings(_env_file=None)


def test_caminhos_das_bases_nao_se_cruzam(monkeypatch):
    monkeypatch.setenv("RAG_BASE", "demo")
    demo = Settings(_env_file=None).rag_paths()
    monkeypatch.setenv("RAG_BASE", "real")
    real = Settings(_env_file=None).rag_paths()
    for chave in ("knowledge_dir", "persist_directory", "collection_name", "golden"):
        assert demo[chave] != real[chave]
    assert real["persist_directory"] == "./chroma_db"
    assert real["collection_name"] == "company_policies"


def test_base_demo_tem_documentos_ficticios():
    arquivos = _md(DEMO_DIR)
    assert len(arquivos) == 6
    for nome in arquivos:
        with open(os.path.join(DEMO_DIR, nome), encoding="utf-8") as fh:
            assert "Documento fictício para demonstração" in fh.read(), nome
    assert not set(arquivos) & set(_md(REAL_DIR)), "nomes de arquivo repetidos entre demo e real"


def test_consulta_demo_nunca_retorna_trecho_da_base_real(tmp_path):
    store = PolicyVectorStore(persist_directory=str(tmp_path / "demo"), collection_name="company_policies_demo")
    store.ingest_directory(DEMO_DIR)
    reais = set(_md(REAL_DIR))
    perguntas = [
        "Como solicito férias?", "Como funciona o banco de horas?", "Quais benefícios a empresa oferece?",
        "Plano de carreira", "Como me ausentar do trabalho?", "Quais os cuidados com o servidor?",
        "Regras de sprint e Discord", "Qual a capital da França?",
    ]
    for p in perguntas:
        for doc, _ in store.similarity_search_with_score(p, k=10):
            assert doc.metadata["source"] not in reais
            assert doc.metadata["source"] in _md(DEMO_DIR)


def test_store_padrao_usa_base_ativa(monkeypatch):
    from src.rag import vector_store
    monkeypatch.setenv("RAG_BASE", "demo")
    monkeypatch.setattr(vector_store, "settings", Settings(_env_file=None))
    s = PolicyVectorStore()
    assert s.persist_directory == "./chroma_db_demo"
    assert s.collection_name == "company_policies_demo"


def test_nota_minima_padrao_por_base_e_override_por_env(monkeypatch):
    monkeypatch.delenv("RAG_MIN_RELEVANCE", raising=False)
    monkeypatch.setenv("RAG_BASE", "demo")
    demo = Settings(_env_file=None)
    monkeypatch.setenv("RAG_BASE", "real")
    real = Settings(_env_file=None)
    assert demo.min_relevance() == demo.rag_paths()["min_relevance"]["local"]
    assert demo.min_relevance() != real.min_relevance()
    assert real.min_relevance() == real.rag_paths()["min_relevance"]["local"]
    monkeypatch.setenv("RAG_MIN_RELEVANCE", "0.42")
    assert Settings(_env_file=None).min_relevance() == 0.42
    monkeypatch.setenv("RAG_MIN_RELEVANCE", "")
    assert Settings(_env_file=None).min_relevance() == real.rag_paths()["min_relevance"]["local"]
