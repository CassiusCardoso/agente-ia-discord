import sqlite3

import pytest

from src.integrations.chamados.store import ChamadosStore, TransicaoInvalida

JOYCE, NATALIA = 111, 222


@pytest.fixture
def store():
    return ChamadosStore(":memory:")


def novo(store, key="CHAM-1", thread=1000):
    return store.criar_chamado(key, NATALIA, "Ajuda com deploy", jira_url="http://j/" + key,
                               thread_id=thread, responsavel_id=JOYCE)


def test_usuario_upsert_preserva_campos(store):
    assert store.get_usuario(JOYCE) is None
    store.upsert_usuario(JOYCE, jira_account_id="abc", jira_nome="Joyce")
    u = store.upsert_usuario(JOYCE, jira_nome="Joyce S.")
    assert (u.jira_account_id, u.jira_nome) == ("abc", "Joyce S.")
    assert not hasattr(u, "horario_saida")


def test_chamado_consultas_e_unicidade(store):
    c = novo(store)
    assert c.status == "aberto" and c.criado_em.tzinfo is not None
    assert store.get_chamado(c.id) == c
    assert store.get_chamado_por_thread(1000) == c
    assert store.get_chamado_por_jira_key("CHAM-1") == c
    with pytest.raises(sqlite3.IntegrityError):
        novo(store, key="CHAM-1", thread=2000)
    with pytest.raises(sqlite3.IntegrityError):
        novo(store, key="CHAM-2", thread=1000)


def test_vincular_thread(store):
    c = store.criar_chamado("CHAM-9", NATALIA, "x")
    assert c.thread_id is None
    c = store.vincular_thread(c.id, 555, 777)
    assert (c.thread_id, c.mensagem_id) == (555, 777)


def test_resolver_e_reabrir(store):
    c = novo(store)
    c = store.atualizar_status(c.id, "resolvido")
    assert c.status == "resolvido" and c.resolvido_em is not None
    assert store.atualizar_status(c.id, "aberto").resolvido_em is None


@pytest.mark.parametrize("status", ["em_andamento", "pausado", "bogus"])
def test_status_fora_de_aberto_e_resolvido_e_invalido(store, status):
    c = novo(store)
    with pytest.raises(TransicaoInvalida):
        store.atualizar_status(c.id, status)


def test_arquivo_persiste(tmp_path):
    p = str(tmp_path / "c.db")
    c = novo(ChamadosStore(p))
    assert ChamadosStore(p).get_chamado(c.id).jira_key == "CHAM-1"


def test_default_db_path(monkeypatch):
    from src.integrations.chamados import store as mod
    monkeypatch.setenv("CHAMADOS_DB_PATH", "/x/y.db")
    assert mod.default_db_path() == "/x/y.db"
    monkeypatch.delenv("CHAMADOS_DB_PATH")
    assert mod.default_db_path().endswith("chamados.db")


def test_chamado_tipo_e_urgencia(store):
    c = store.criar_chamado("CHAM-9", NATALIA, "t", tipo="Bug", urgencia="Alta")
    assert (c.tipo, c.urgencia) == ("Bug", "Alta")
    sem = store.criar_chamado("CHAM-10", NATALIA, "t")
    assert (sem.tipo, sem.urgencia) == (None, None)


def test_migracao_adiciona_colunas_em_banco_antigo(tmp_path):
    caminho = str(tmp_path / "antigo.db")
    db = sqlite3.connect(caminho)
    db.executescript("""
        CREATE TABLE chamados (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            jira_key TEXT NOT NULL UNIQUE, jira_url TEXT, thread_id INTEGER UNIQUE,
            mensagem_id INTEGER, solicitante_id INTEGER NOT NULL, responsavel_id INTEGER,
            titulo TEXT NOT NULL, tarefa_relacionada TEXT,
            status TEXT NOT NULL DEFAULT 'aberto'
                CHECK (status IN ('aberto','em_andamento','pausado','resolvido')),
            criado_em TEXT NOT NULL, resolvido_em TEXT);
        INSERT INTO chamados(jira_key,solicitante_id,titulo,criado_em)
            VALUES ('OLD-1', 1, 'antigo', '2026-10-01T10:00:00Z');
    """)
    db.commit()
    db.close()
    for _ in range(2):  # idempotente: reabrir não falha
        s = ChamadosStore(caminho)
        antigo = s.get_chamado_por_jira_key("OLD-1")
        assert (antigo.tipo, antigo.urgencia) == (None, None)
    novo_ = s.criar_chamado("NEW-1", 1, "t", tipo="Dúvida técnica", urgencia="Normal")
    assert (novo_.tipo, novo_.urgencia) == ("Dúvida técnica", "Normal")


def test_migracao_apaga_dados_do_cronometro(tmp_path):
    caminho = str(tmp_path / "cronometro.db")
    db = sqlite3.connect(caminho)
    db.executescript("""
        CREATE TABLE usuarios (
            discord_id INTEGER PRIMARY KEY, jira_account_id TEXT, jira_nome TEXT,
            horario_saida TEXT NOT NULL DEFAULT '17:00', atualizado_em TEXT NOT NULL);
        INSERT INTO usuarios VALUES (111, 'abc', 'Joyce', '18:00', '2026-10-01T10:00:00Z');
        CREATE TABLE chamados (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            jira_key TEXT NOT NULL UNIQUE, jira_url TEXT, thread_id INTEGER UNIQUE,
            mensagem_id INTEGER, solicitante_id INTEGER NOT NULL, responsavel_id INTEGER,
            titulo TEXT NOT NULL, tarefa_relacionada TEXT,
            status TEXT NOT NULL DEFAULT 'aberto'
                CHECK (status IN ('aberto','em_andamento','pausado','resolvido')),
            criado_em TEXT NOT NULL, resolvido_em TEXT, tipo TEXT, urgencia TEXT);
        INSERT INTO chamados(jira_key,solicitante_id,titulo,status,criado_em) VALUES
            ('OLD-1', 1, 'a', 'em_andamento', '2026-10-01T10:00:00Z'),
            ('OLD-2', 1, 'b', 'pausado', '2026-10-01T10:00:00Z'),
            ('OLD-3', 1, 'c', 'resolvido', '2026-10-01T10:00:00Z');
        CREATE TABLE sessoes (id INTEGER PRIMARY KEY, chamado_id INTEGER, inicio TEXT);
        INSERT INTO sessoes VALUES (1, 1, '2026-10-01T10:00:00Z');
    """)
    db.commit()
    db.close()
    for _ in range(2):  # idempotente
        s = ChamadosStore(caminho)
    tabelas = {r[0] for r in s._db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "sessoes" not in tabelas
    colunas = {r["name"] for r in s._db.execute("PRAGMA table_info(usuarios)")}
    assert "horario_saida" not in colunas
    assert s.get_usuario(111).jira_nome == "Joyce"
    assert [s.get_chamado_por_jira_key(k).status for k in ("OLD-1", "OLD-2", "OLD-3")] == [
        "aberto", "aberto", "resolvido"]


def test_listar_e_remover_usuarios(store):
    assert store.listar_usuarios() == []
    store.upsert_usuario(NATALIA, jira_nome="Natália")
    store.upsert_usuario(JOYCE, jira_nome="Joyce")
    store.upsert_usuario(333)
    assert [u.discord_id for u in store.listar_usuarios()] == [JOYCE, NATALIA, 333]
    assert store.remover_usuario(JOYCE) is True
    assert store.remover_usuario(JOYCE) is False
    assert store.get_usuario(JOYCE) is None
    assert [u.discord_id for u in store.listar_usuarios()] == [NATALIA, 333]
