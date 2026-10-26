"""Configuração comum dos testes.

Os testes usam SEMPRE embeddings locais (fastembed, requirements-dev.txt): sem rede, sem custo e
sem mandar nenhum documento (inclusive da base real) para a API do Gemini. Definido antes de
qualquer import de src.config, que lê o ambiente uma vez.
"""

import os

import pytest

os.environ["EMBEDDING_PROVIDER"] = "local"

_INDICES_DO_PROJETO = ("./chroma_db_demo", "./chroma_db")


@pytest.fixture(scope="session")
def _dir_indices_de_teste(tmp_path_factory):
    return tmp_path_factory.mktemp("indices_projeto")


@pytest.fixture(autouse=True)
def _isola_indices_do_projeto(monkeypatch, _dir_indices_de_teste):
    """Testes que abrem a base ativa usam uma cópia temporária, indexada com embeddings locais.
    Sem isso, abrir chroma_db_demo/ ou chroma_db/ com outro modelo apagaria o índice do projeto
    (que em uso normal é do Gemini)."""
    from src.rag import vector_store as vs

    original = vs.PolicyVectorStore._abrir_colecao
    projeto = {os.path.abspath(p): os.path.basename(p) for p in _INDICES_DO_PROJETO}

    def _abrir(self):
        nome = projeto.get(os.path.abspath(self.persist_directory))
        if nome is None:
            return original(self)
        real = self.persist_directory
        self.persist_directory = str(_dir_indices_de_teste / nome)
        try:
            return original(self)
        finally:
            self.persist_directory = real

    monkeypatch.setattr(vs.PolicyVectorStore, "_abrir_colecao", _abrir)
