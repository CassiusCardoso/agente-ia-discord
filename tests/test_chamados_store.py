import sqlite3
from datetime import datetime, timezone

import pytest

from src.integrations.chamados import timer
from src.integrations.chamados.store import (
    ChamadosStore, SessaoJaAberta, TransicaoInvalida,
)
from src.integrations.chamados.timer import TZ

JOYCE, NATALIA = 111, 222


def sp(d, h, m=0):
    return datetime(2026, 10, d, h, m, tzinfo=TZ)


@pytest.fixture
def store():
    return ChamadosStore(":memory:")


def novo(store, key="CHAM-1", thread=1000):
    return store.criar_chamado(key, NATALIA, "Ajuda com deploy", jira_url="http://j/" + key,
                               thread_id=thread, responsavel_id=JOYCE)


def test_usuario_upsert_preserva_campos(store):
    assert store.get_usuario(JOYCE) is None
    u = store.upsert_usuario(JOYCE, jira_account_id="abc", jira_nome="Joyce")
    assert u.horario_saida == "17:00"
    u = store.upsert_usuario(JOYCE, horario_saida="18:30")
    assert (u.jira_account_id, u.jira_nome, u.horario_saida) == ("abc", "Joyce", "18:30")
    with pytest.raises(ValueError):
        store.upsert_usuario(JOYCE, horario_saida="99:00")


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


def test_iniciar_sessao_calcula_corte_pelo_usuario(store):
    c = novo(store)
    store.upsert_usuario(JOYCE, horario_saida="16:00")
    s = store.iniciar_sessao(c.id, JOYCE, sp(13, 14, 55))
    assert s.status == "aberta" and s.fim is None
    assert s.corte == sp(13, 16)
    assert store.get_chamado(c.id).status == "em_andamento"


def test_iniciar_sessao_usuario_sem_cadastro_usa_17h(store):
    c = novo(store)
    assert store.iniciar_sessao(c.id, JOYCE, sp(13, 10)).corte == sp(13, 17)


def test_uma_sessao_aberta_por_chamado(store):
    c = novo(store)
    store.iniciar_sessao(c.id, JOYCE, sp(13, 10))
    with pytest.raises(SessaoJaAberta) as e:
        store.iniciar_sessao(c.id, 333, sp(13, 11))
    assert e.value.mesmo_chamado and e.value.chamado.id == c.id


def test_uma_sessao_aberta_por_pessoa(store):
    c1, c2 = novo(store, "CHAM-1", 1), novo(store, "CHAM-2", 2)
    store.iniciar_sessao(c1.id, JOYCE, sp(13, 10))
    with pytest.raises(SessaoJaAberta) as e:
        store.iniciar_sessao(c2.id, JOYCE, sp(13, 11))
    assert e.value.chamado.jira_key == "CHAM-1" and not e.value.mesmo_chamado
    assert store.sessao_aberta_do_chamado(c2.id) is None
    store.iniciar_sessao(c2.id, 333, sp(13, 11))  # outra pessoa pode
    assert len(store.sessoes_abertas()) == 2


def test_indice_parcial_protege_contra_insert_direto(store):
    c = novo(store)
    store.iniciar_sessao(c.id, JOYCE, sp(13, 10))
    with pytest.raises(sqlite3.IntegrityError):
        store._db.execute("INSERT INTO sessoes(chamado_id,discord_id,inicio,corte,status)"
                          " VALUES (?,?,?,?,'aberta')", (c.id, 9, "x", "y"))


def test_fluxo_completo_duas_sessoes_dois_worklogs(store):
    c = novo(store)
    s1 = store.iniciar_sessao(c.id, JOYCE, sp(13, 14, 55))
    s1 = store.pausar_sessao(s1.id, sp(13, 17))
    assert s1.status == "pendente" and not s1.auto_pausada
    assert s1.duracao_seg == 2 * 3600 + 300
    assert store.get_chamado(c.id).status == "pausado"
    assert store.sessao_aberta_do_chamado(c.id) is None

    s2 = store.iniciar_sessao(c.id, JOYCE, sp(14, 9, 10))
    s2 = store.pausar_sessao(s2.id, sp(14, 10, 30))
    assert [s.id for s in store.sessoes_pendentes_do_chamado(c.id)] == [s1.id, s2.id]

    store.registrar_envio(s1.id, 2 * 3600, "10001")
    store.registrar_envio(s2.id, 80 * 60, "10002")
    assert store.total_segundos_enviados(c.id) == 2 * 3600 + 80 * 60
    assert store.sessoes_pendentes_do_chamado(c.id) == []

    c = store.atualizar_status(c.id, "resolvido", now=sp(14, 10, 31))
    assert c.status == "resolvido" and c.resolvido_em is not None


def test_pausa_automatica_retroativa_via_store(store):
    c = novo(store)
    store.iniciar_sessao(c.id, JOYCE, sp(13, 14))
    agora = sp(14, 9)  # bot ficou fora do ar a noite toda
    for s, fim in timer.sessoes_vencidas(store.sessoes_abertas(), agora):
        store.pausar_sessao(s.id, fim, auto=True)
    p = store.sessoes_pendentes_do_chamado(c.id)[0]
    assert p.auto_pausada and p.fim == sp(13, 17).astimezone(timezone.utc)
    assert store.sessoes_abertas() == []


def test_registrar_envio_atomico(store):
    c = novo(store)
    s = store.iniciar_sessao(c.id, JOYCE, sp(13, 14))
    store.pausar_sessao(s.id, sp(13, 15))
    e = store.registrar_envio(s.id, 3000, "42")
    assert (e.status, e.duracao_confirmada_seg, e.worklog_id) == ("enviada", 3000, "42")
    assert store.total_segundos_enviados(c.id) == 3000
    with pytest.raises(TransicaoInvalida):
        store.registrar_envio(s.id, 3000, "43")   # já enviada
    with pytest.raises(TransicaoInvalida):
        store.registrar_envio(9999, 60, "1")


def test_registrar_envio_rejeita_aberta_e_duracao_invalida(store):
    c = novo(store)
    s = store.iniciar_sessao(c.id, JOYCE, sp(13, 14))
    with pytest.raises(TransicaoInvalida):
        store.registrar_envio(s.id, 600, "1")     # ainda aberta
    store.pausar_sessao(s.id, sp(13, 15))
    with pytest.raises(ValueError):
        store.registrar_envio(s.id, 0, "1")
    assert store.get_sessao(s.id).status == "pendente"


def test_ajustar_sessao_enviada_so_em_enviada(store):
    c = novo(store)
    s = store.iniciar_sessao(c.id, JOYCE, sp(13, 14))
    with pytest.raises(TransicaoInvalida):
        store.ajustar_sessao_enviada(s.id, 600)   # aberta
    store.pausar_sessao(s.id, sp(13, 15))
    with pytest.raises(TransicaoInvalida):
        store.ajustar_sessao_enviada(s.id, 600)   # pendente
    store.registrar_envio(s.id, 3600, "7")
    with pytest.raises(ValueError):
        store.ajustar_sessao_enviada(s.id, 17 * 3600)
    a = store.ajustar_sessao_enviada(s.id, 1800)
    assert a.status == "enviada" and a.duracao_confirmada_seg == 1800 and a.worklog_id == "7"
    assert store.total_segundos_enviados(c.id) == 1800


def test_sessoes_pendentes_de_todos_os_chamados(store):
    c1, c2 = novo(store, "CHAM-1", 1), novo(store, "CHAM-2", 2)
    s1 = store.iniciar_sessao(c1.id, JOYCE, sp(13, 10))
    s2 = store.iniciar_sessao(c2.id, 333, sp(13, 10))
    assert store.sessoes_pendentes() == []
    store.pausar_sessao(s2.id, sp(13, 11))
    store.pausar_sessao(s1.id, sp(13, 11))
    assert [s.id for s in store.sessoes_pendentes()] == [s1.id, s2.id]
    store.registrar_envio(s1.id, 600, "1")
    assert [s.id for s in store.sessoes_pendentes()] == [s2.id]


def test_pausar_nao_deixa_fim_antes_do_inicio(store):
    c = novo(store)
    s = store.iniciar_sessao(c.id, JOYCE, sp(13, 10))
    assert store.pausar_sessao(s.id, sp(13, 9)).fim == s.inicio


def test_transicoes_invalidas_sessao(store):
    c = novo(store)
    s = store.iniciar_sessao(c.id, JOYCE, sp(13, 10))
    store.pausar_sessao(s.id, sp(13, 11))
    with pytest.raises(TransicaoInvalida):
        store.pausar_sessao(s.id, sp(13, 12))   # já pendente
    store.registrar_envio(s.id, 600, "1")
    with pytest.raises(TransicaoInvalida):
        store.pausar_sessao(s.id, sp(13, 12))   # já enviada
    with pytest.raises(TransicaoInvalida):
        store.pausar_sessao(9999, sp(13, 12))


def test_transicoes_invalidas_chamado(store):
    c = novo(store)
    s = store.iniciar_sessao(c.id, JOYCE, sp(13, 10))
    with pytest.raises(TransicaoInvalida):
        store.atualizar_status(c.id, "resolvido")   # sessao aberta
    with pytest.raises(TransicaoInvalida):
        store.atualizar_status(c.id, "bogus")
    store.pausar_sessao(s.id, sp(13, 11))
    store.atualizar_status(c.id, "resolvido")
    with pytest.raises(TransicaoInvalida):
        store.iniciar_sessao(c.id, JOYCE, sp(13, 12))
    with pytest.raises(TransicaoInvalida):
        store.atualizar_status(c.id, "pausado")
    assert store.atualizar_status(c.id, "aberto").resolvido_em is None


def test_arquivo_persiste(tmp_path):
    p = str(tmp_path / "c.db")
    a = ChamadosStore(p)
    c = novo(a)
    a.iniciar_sessao(c.id, JOYCE, sp(13, 10))
    b = ChamadosStore(p)
    assert b.get_chamado(c.id).jira_key == "CHAM-1" and len(b.sessoes_abertas()) == 1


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
