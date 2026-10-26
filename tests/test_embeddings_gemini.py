"""Embeddings no Gemini e trava da base real, sem rede (cliente falso)."""

import os
from types import SimpleNamespace

import pytest

from src.config import Settings
from src.rag import embeddings as emb
from src.rag import vector_store


class _ModelsFalso:
    def __init__(self):
        self.chamadas = []

    def embed_content(self, model, contents, config):
        self.chamadas.append([c.parts[0].text for c in contents])
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[3.0, 4.0]) for _ in contents])


def _gemini_falso(monkeypatch):
    from google.genai import types

    g = emb.GeminiEmbeddings.__new__(emb.GeminiEmbeddings)
    g._types = types
    g._client = SimpleNamespace(models=_ModelsFalso())
    g._config = None
    return g


def test_documento_leva_titulo_do_prefixo_do_chunk(monkeypatch):
    g = _gemini_falso(monkeypatch)
    g.embed_documents(["Documento: Política de Férias - Vértice | Seção: Pedido\nTexto", "sem prefixo"])
    textos = g._client.models.chamadas[0]
    assert textos[0].startswith("title: Política de Férias - Vértice | text: Documento:")
    assert textos[1] == "title: none | text: sem prefixo"


def test_pergunta_leva_prefixo_de_busca_e_vetor_normalizado(monkeypatch):
    g = _gemini_falso(monkeypatch)
    vetor = g.embed_query("Quantos dias de férias?")
    assert g._client.models.chamadas[0] == ["task: search result | query: Quantos dias de férias?"]
    assert vetor == pytest.approx([0.6, 0.8])


def test_documentos_vao_em_lotes_de_um_content_por_texto(monkeypatch):
    g = _gemini_falso(monkeypatch)
    vetores = g.embed_documents([f"t{i}" for i in range(emb.GEMINI_LOTE + 3)])
    assert len(vetores) == emb.GEMINI_LOTE + 3
    assert [len(c) for c in g._client.models.chamadas] == [emb.GEMINI_LOTE, 3]


def test_nome_do_modelo_muda_com_o_provedor(monkeypatch):
    monkeypatch.setattr(emb, "settings", SimpleNamespace(embedding_provider="gemini"))
    assert emb.embedding_model_name() == "gemini-embedding-2@768"
    monkeypatch.setattr(emb, "settings", SimpleNamespace(embedding_provider="local"))
    assert emb.embedding_model_name() == emb.LOCAL_MODEL_NAME


def test_provedor_padrao_e_gemini_e_invalido_e_rejeitado(monkeypatch):
    monkeypatch.delenv("EMBEDDING_PROVIDER", raising=False)
    assert Settings(_env_file=None).embedding_provider == "gemini"
    monkeypatch.setenv("EMBEDDING_PROVIDER", "openai")
    with pytest.raises(Exception):
        Settings(_env_file=None)


def _settings_bloqueado(monkeypatch, base="demo", autorizado=False):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "gemini")
    monkeypatch.setenv("RAG_BASE", base)
    monkeypatch.setenv("RAG_REAL_AUTORIZADO", "true" if autorizado else "false")
    s = Settings(_env_file=None)
    monkeypatch.setattr(vector_store, "settings", s)
    # Nenhum teste aqui pode chegar a criar o cliente do Gemini.
    monkeypatch.setattr(vector_store, "get_embedding_model", lambda: pytest.fail("criou embeddings"))
    return s


def test_base_real_com_gemini_sem_autorizacao_nao_abre(monkeypatch):
    _settings_bloqueado(monkeypatch, base="real")
    with pytest.raises(vector_store.BaseRealNaoAutorizada):
        vector_store.PolicyVectorStore()


def test_indice_real_explicito_tambem_e_bloqueado(monkeypatch):
    _settings_bloqueado(monkeypatch, base="demo")
    with pytest.raises(vector_store.BaseRealNaoAutorizada):
        vector_store.PolicyVectorStore(persist_directory="./chroma_db")


def test_ingerir_documentos_reais_e_bloqueado(monkeypatch, tmp_path):
    _settings_bloqueado(monkeypatch, base="demo")
    store = vector_store.PolicyVectorStore.__new__(vector_store.PolicyVectorStore)
    with pytest.raises(vector_store.BaseRealNaoAutorizada):
        store.ingest_directory(os.path.join("data", "curated_knowledge"))
    with pytest.raises(vector_store.BaseRealNaoAutorizada):
        store.ingest_file(os.path.join("data", "raw_policies", "politica_trabalho_remoto.md"))


def test_autorizacao_ou_provedor_local_liberam_a_base_real(monkeypatch):
    assert not _settings_bloqueado(monkeypatch, base="real", autorizado=True).base_real_bloqueada()
    monkeypatch.setenv("EMBEDDING_PROVIDER", "local")
    monkeypatch.setenv("RAG_REAL_AUTORIZADO", "false")
    assert not Settings(_env_file=None).base_real_bloqueada()


def test_tool_responde_indisponivel_quando_bloqueada(monkeypatch):
    from src.tools import policy_tools

    def _bloqueia(*a, **k):
        raise vector_store.BaseRealNaoAutorizada("x")

    monkeypatch.setattr(policy_tools, "buscar_relevantes", _bloqueia)
    assert policy_tools.consultar_politicas_internas.invoke({"query": "férias"}) == policy_tools.MSG_RAG_INDISPONIVEL
