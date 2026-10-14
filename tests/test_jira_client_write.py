"""Testes offline da camada de escrita do cliente Jira (chamados)."""

from datetime import datetime, timedelta, timezone

import pytest

from src.config import settings
from src.integrations.jira_client import ChamadoIssue, JiraError
from tests.jira_fakes import BASE, fake_client as _client, fake_resp as _resp

BRT = timezone(timedelta(hours=-3))


TIPOS = {"issueTypes": [
    {"id": "1", "name": "Subtarefa", "subtask": True},
    {"id": "2", "name": "Tarefa", "subtask": False},
    {"id": "3", "name": "Chamado", "subtask": False},
]}


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(settings, "jira_chamados_issue_type", None)
    monkeypatch.setattr(settings, "jira_chamados_link_type", "Relates")


def test_criar_chamado_primeiro_nao_subtask_e_url():
    c, s = _client(get=[_resp(200, TIPOS)], post=[_resp(201, {"key": "CH-1"})])
    r = c.criar_chamado("CH", "Ajuda", "linha1\nlinha2", "joyce", "nat", "Natália")
    assert r == ChamadoIssue("CH-1", f"{BASE}/browse/CH-1")
    f = s.post.call_args.kwargs["json"]["fields"]
    assert f["issuetype"] == {"id": "2"}
    assert f["assignee"] == {"accountId": "joyce"}
    assert f["reporter"] == {"accountId": "nat"}
    assert len(f["description"]["content"]) == 2


def test_criar_chamado_tipo_configurado_case_insensitive(monkeypatch):
    monkeypatch.setattr(settings, "jira_chamados_issue_type", "chamado")
    c, s = _client(get=[_resp(200, TIPOS)], post=[_resp(201, {"key": "CH-2"})])
    c.criar_chamado("CH", "x", "y", "joyce")
    assert s.post.call_args.kwargs["json"]["fields"]["issuetype"] == {"id": "3"}


def test_criar_chamado_tipos_em_cache():
    c, s = _client(get=[_resp(200, TIPOS)],
                   post=[_resp(201, {"key": "CH-1"}), _resp(201, {"key": "CH-2"})])
    c.criar_chamado("CH", "a", "b", "j")
    c.criar_chamado("CH", "a", "b", "j")
    assert s.get.call_count == 1


def test_criar_chamado_reporter_recusado_refaz_sem_reporter():
    erro = _resp(400, {"errors": {"reporter": "não pode ser definido"}})
    c, s = _client(get=[_resp(200, TIPOS)], post=[erro, _resp(201, {"key": "CH-3"})])
    r = c.criar_chamado("CH", "t", "desc", "joyce", "nat", "Natália")
    assert r.key == "CH-3"
    assert s.post.call_count == 2
    f = s.post.call_args.kwargs["json"]["fields"]
    assert "reporter" not in f
    assert f["description"]["content"][0]["content"][0]["text"] == "Solicitante: Natália"


def test_criar_chamado_400_sem_reporter_propaga():
    c, _ = _client(get=[_resp(200, TIPOS)], post=[_resp(400, {"errors": {"summary": "x"}})])
    with pytest.raises(JiraError) as e:
        c.criar_chamado("CH", "t", "d", "j", "nat", "N")
    assert e.value.reason == "Dados inválidos para o Jira."


def test_criar_chamado_projeto_invalido():
    c, _ = _client()
    with pytest.raises(JiraError):
        c.criar_chamado("x; DROP", "t", "d", "j")


def test_vincular_issues_ok_e_origem_inexistente():
    c, s = _client(get=[_resp(200, {})], post=[_resp(201)])
    c.vincular_issues("LOR-123", "CH-1")
    body = s.post.call_args.kwargs["json"]
    assert body["type"] == {"name": "Relates"}
    assert body["inwardIssue"] == {"key": "LOR-123"}

    c, s = _client(get=[_resp(404)])
    with pytest.raises(JiraError) as e:
        c.vincular_issues("LOR-999", "CH-1")
    assert e.value.reason == "Tarefa relacionada não encontrada no Jira."
    s.post.assert_not_called()


def test_vincular_issues_aceita_200():
    c, s = _client(get=[_resp(200, {})], post=[_resp(200)])
    c.vincular_issues("LOR-123", "CH-1")
    assert s.post.call_count == 1


def test_atualizar_worklog_formato_e_arredondamento():
    c, s = _client(put=[_resp(200, {"id": "777"})])
    c.atualizar_worklog("CH-1", "777", 125)
    assert s.put.call_args.args[0].endswith("/rest/api/3/issue/CH-1/worklog/777")
    assert s.put.call_args.kwargs["json"] == {"timeSpentSeconds": 120}
    assert s.put.call_args.kwargs["params"] == {"adjustEstimate": "leave"}
    c, s = _client(put=[_resp(200)])
    c.atualizar_worklog("CH-1", "777", 10)
    assert s.put.call_args.kwargs["json"] == {"timeSpentSeconds": 60}


def test_atualizar_worklog_id_invalido_e_key_invalida():
    c, s = _client()
    for ruim in ("", "12a", "../1", "1/2"):
        with pytest.raises(JiraError) as e:
            c.atualizar_worklog("CH-1", ruim, 60)
        assert e.value.reason == "Registro de horas inválido."
    with pytest.raises(JiraError):
        c.atualizar_worklog("ch-1", "1", 60)
    s.put.assert_not_called()


def test_atualizar_worklog_404():
    c, _ = _client(put=[_resp(404)])
    with pytest.raises(JiraError) as e:
        c.atualizar_worklog("CH-1", "777", 60)
    assert e.value.reason == "Registro de horas não encontrado no Jira."


def test_vincular_issues_chave_invalida():
    c, _ = _client()
    with pytest.raises(JiraError) as e:
        c.vincular_issues("lor-1", "CH-1")
    assert e.value.reason == "Tarefa inválida."


def _status(cat):
    return _resp(200, {"fields": {"status": {"statusCategory": {"key": cat}}}})


def test_transicionar_escolhe_por_categoria():
    trans = {"transitions": [
        {"id": "11", "to": {"statusCategory": {"key": "indeterminate"}}},
        {"id": "31", "to": {"statusCategory": {"key": "done"}}},
    ]}
    c, s = _client(get=[_status("new"), _resp(200, trans)], post=[_resp(204)])
    c.transicionar("CH-1", "done")
    assert s.post.call_args.kwargs["json"] == {"transition": {"id": "31"}}


def test_transicionar_noop_e_indisponivel():
    c, s = _client(get=[_status("done")])
    c.transicionar("CH-1", "done")
    s.post.assert_not_called()

    c, _ = _client(get=[_status("new"), _resp(200, {"transitions": []})])
    with pytest.raises(JiraError) as e:
        c.transicionar("CH-1", "done")
    assert e.value.reason == "Transição indisponível no Jira."


def test_comentar_adf():
    c, s = _client(post=[_resp(201, {"id": "1"})])
    c.comentar("CH-1", "oi")
    assert s.post.call_args.kwargs["json"]["body"]["type"] == "doc"


def test_registrar_worklog_formato_e_arredondamento():
    c, s = _client(post=[_resp(201, {"id": 777})])
    ini = datetime(2026, 10, 13, 14, 55, tzinfo=BRT)
    assert c.registrar_worklog("CH-1", ini, 10, "sessão") == "777"
    body = s.post.call_args.kwargs["json"]
    assert body["started"] == "2026-10-13T14:55:00.000-0300"
    assert body["timeSpentSeconds"] == 60
    c2, s2 = _client(post=[_resp(201, {"id": "8"})])
    c2.registrar_worklog("CH-1", ini, 125)
    assert s2.post.call_args.kwargs["json"]["timeSpentSeconds"] == 120
    assert "comment" not in s2.post.call_args.kwargs["json"]


def test_registrar_worklog_naive_levanta():
    c, _ = _client()
    with pytest.raises(ValueError):
        c.registrar_worklog("CH-1", datetime(2026, 10, 13, 14, 55), 60)


def test_buscar_usuario_email_exato_e_fallback():
    users = [
        {"accountId": "bot", "accountType": "app", "displayName": "Bot"},
        {"accountId": "a1", "accountType": "atlassian", "displayName": "Outra",
         "emailAddress": "outra@x.com"},
        {"accountId": "a2", "accountType": "atlassian", "displayName": "Joyce",
         "emailAddress": "Joyce@x.com"},
    ]
    c, _ = _client(get=[_resp(200, users)])
    assert c.buscar_usuario_por_email("joyce@x.com") == ("a2", "Joyce")

    sem_email = [{"accountId": "bot", "accountType": "app"},
                 {"accountId": "a3", "accountType": "atlassian", "displayName": "Ana"}]
    c, _ = _client(get=[_resp(200, sem_email)])
    assert c.buscar_usuario_por_email("ana@x.com") == ("a3", "Ana")

    c, _ = _client(get=[_resp(200, [])])
    assert c.buscar_usuario_por_email("z@x.com") is None


@pytest.mark.parametrize("status,msg", [
    (400, "Dados inválidos para o Jira."),
    (401, "Sem permissão para alterar o Jira."),
    (403, "Sem permissão para alterar o Jira."),
    (404, "Item não encontrado no Jira."),
    (500, "Jira indisponível no momento."),
])
def test_erros_de_escrita(status, msg):
    c, _ = _client(post=[_resp(status)])
    with pytest.raises(JiraError) as e:
        c.comentar("CH-1", "x")
    assert e.value.reason == msg
