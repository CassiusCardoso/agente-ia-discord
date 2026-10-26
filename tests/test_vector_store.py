import os
import shutil
import pytest
from src.rag.vector_store import PolicyVectorStore


@pytest.fixture
def temp_vector_store(tmp_path):
    persist_dir = str(tmp_path / "test_chroma")
    store = PolicyVectorStore(persist_directory=persist_dir, collection_name="test_collection")
    yield store
    if os.path.exists(persist_dir):
        shutil.rmtree(persist_dir, ignore_errors=True)


def test_ingest_and_search_policy(temp_vector_store):
    policy_path = os.path.join("data", "raw_policies", "politica_trabalho_remoto.md")
    assert os.path.exists(policy_path)

    # Ingestão
    chunks_count = temp_vector_store.ingest_file(policy_path)
    assert chunks_count > 0

    # Busca Semântica
    results = temp_vector_store.similarity_search("Quantos dias de home office?", k=2)
    assert len(results) > 0
    assert "source" in results[0].metadata
    assert results[0].metadata["source"] == "politica_trabalho_remoto.md"
    assert len(results[0].page_content) > 0


def test_colecao_grava_o_modelo_de_embeddings(temp_vector_store):
    from src.rag.embeddings import embedding_model_name

    temp_vector_store.ingest_file(os.path.join("data", "raw_policies", "politica_trabalho_remoto.md"))
    assert temp_vector_store.store._collection.metadata["embedding_model"] == embedding_model_name()


def test_colecao_de_outro_modelo_e_recriada_vazia(tmp_path):
    persist = str(tmp_path / "chroma_antigo")
    antigo = PolicyVectorStore(persist_directory=persist, collection_name="colecao_teste")
    antigo.ingest_file(os.path.join("data", "raw_policies", "politica_trabalho_remoto.md"))
    antigo.store._collection.modify(metadata={"embedding_model": "modelo-antigo"})
    assert antigo.store._collection.count() > 0

    novo = PolicyVectorStore(persist_directory=persist, collection_name="colecao_teste")
    assert novo.store._collection.count() == 0
    assert novo.store._collection.metadata["embedding_model"] != "modelo-antigo"
    # depois do reset, reindexar funciona
    assert novo.ingest_file(os.path.join("data", "raw_policies", "politica_trabalho_remoto.md")) > 0
