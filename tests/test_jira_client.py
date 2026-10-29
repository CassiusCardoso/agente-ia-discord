"""Testes offline do cliente Jira (session do requests mockada)."""

import importlib.util
from unittest.mock import MagicMock

import pytest
import requests

from src.integrations import jira_client as jc
from src.integrations.jira_client import JiraClient, JiraError

BASE = "https://sua-empresa.atlassian.net"


def _resp(status=200, payload=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload if payload is not None else {}
    return r


def _client(*responses):
    session = MagicMock()
    session.headers = {}
    if responses:
        session.get.side_effect = list(responses)
    return JiraClient(BASE + "/jira", "a@b.com", "tok", session=session), session


def _issue(key, status="EM PROGRESSO", cat="indeterminate", assignee="Maria Silva", sprints=None):
    return {
        "key": key,
        "fields": {
            "summary": f"Tarefa {key}",
            "status": {"name": status, "statusCategory": {"key": cat}},
            "assignee": {"displayName": assignee} if assignee else None,
            jc.SPRINT_FIELD: sprints,
        },
    }


def test_base_url_sanitizada():
    c, _ = _client()
    assert c.base_url == BASE


def test_listar_projetos_remove_prefixo_ordena_e_cacheia():
    payload = {
        "isLast": True,
        "values": [
            {"key": "LOR", "name": ". Lorena.IA"},
            {"key": "MKT", "name": "Marketing"},
            {"key": "HOR", "name": ". Horical"},
        ],
    }
    c, s = _client(_resp(200, payload))
    projetos = c.listar_projetos()
    assert [(p.key, p.name) for p in projetos] == [
        ("HOR", "Horical"), ("LOR", "Lorena.IA"), ("MKT", "Marketing")
    ]
    assert c.listar_projetos() == projetos
    assert s.get.call_count == 1  # cache
    c.clear_cache()
    s.get.side_effect = [_resp(200, payload)]
    c.listar_projetos()
    assert s.get.call_count == 2


def test_sprint_ativa_escolhe_active_e_parseia():
    active = {"id": 2, "name": "Sprint 2", "state": "active",
              "startDate": "2026-09-01T10:00:00.000Z", "endDate": "2026-09-15T10:00:00.000Z"}
    future = {"id": 3, "name": "Sprint 3", "state": "future"}
    closed = {"id": 1, "name": "Sprint 1", "state": "closed"}
    payload = {"isLast": True, "issues": [
        _issue("HOR-1", "IMPEDIMENTO", "indeterminate", "Joao Pedro", [closed, active]),
        _issue("HOR-2", "NÃO INICIADO", "new", None, [active]),
        _issue("HOR-3", "FEITO", "done", "Ana", [active]),
        _issue("HOR-4", "NÃO INICIADO", "new", "Zé", [future]),
    ]}
    c, s = _client(_resp(200, payload))
    sp = c.sprint_ativa("HOR")
    assert sp.name == "Sprint 2" and sp.id == 2
    assert sp.start.tzinfo is not None and sp.start.day == 1
    assert sp.end.day == 15
    assert [i.key for i in sp.issues] == ["HOR-1", "HOR-2", "HOR-3"]
    i1, i2, i3 = sp.issues
    assert i1.is_blocked and i1.assignee_first_name == "Joao"
    assert i1.status_category == "indeterminate"
    assert i2.assignee_first_name is None and not i2.is_blocked
    assert i3.status_category == "done"
    assert i1.url == f"{BASE}/browse/HOR-1"
    jql = s.get.call_args.kwargs["params"]["jql"]
    assert 'project = "HOR"' in jql and "openSprints()" in jql
    assert s.get.call_args.kwargs["timeout"] == 8


def test_sprint_inexistente_retorna_none():
    future = {"id": 3, "name": "S3", "state": "future"}
    c, _ = _client(_resp(200, {"isLast": True, "issues": [_issue("HOR-4", sprints=[future])]}))
    assert c.sprint_ativa("HOR") is None
    c2, _ = _client(_resp(200, {"isLast": True, "issues": []}))
    assert c2.sprint_ativa("HOR") is None


def test_backlog_paginacao_next_page_token():
    p1 = {"issues": [_issue("HOR-1"), _issue("HOR-2")], "nextPageToken": "T2", "isLast": False}
    p2 = {"issues": [_issue("HOR-3")], "isLast": True}
    c, s = _client(_resp(200, p1), _resp(200, p2))
    r = c.backlog("HOR")
    assert [i.key for i in r.issues] == ["HOR-1", "HOR-2", "HOR-3"]
    assert not r.truncated
    assert s.get.call_args_list[1].kwargs["params"]["nextPageToken"] == "T2"
    jql = s.get.call_args_list[0].kwargs["params"]["jql"]
    assert "sprint is EMPTY" in jql and "statusCategory != Done" in jql
    c.backlog("HOR")
    assert s.get.call_count == 2  # cache 60s


def test_backlog_trunca_em_500():
    pages = []
    n = 0
    for p in range(6):
        issues = [_issue(f"HOR-{n + k}") for k in range(100)]
        n += 100
        pages.append(_resp(200, {"issues": issues, "nextPageToken": f"T{p}", "isLast": p == 5}))
    c, _ = _client(*pages)
    r = c.backlog("HOR")
    assert len(r.issues) == 500 and r.truncated


def test_backlog_exatamente_500_nao_trunca():
    pages = [_resp(200, {"issues": [_issue(f"HOR-{p * 100 + k}") for k in range(100)],
                         "nextPageToken": f"T{p}", "isLast": p == 4}) for p in range(5)]
    c, _ = _client(*pages)
    r = c.backlog("HOR")
    assert len(r.issues) == 500 and not r.truncated


@pytest.mark.parametrize("bad", ["HOR' OR 1=1", "hor", "", "1AB", "HOR-1", "A" * 11, "HOR AND x"])
def test_chave_invalida(bad):
    c, s = _client()
    for fn in (c.sprint_ativa, c.backlog, c.board_url, c.project_url):
        with pytest.raises(JiraError) as e:
            fn(bad)
        assert e.value.reason == "Projeto inválido."
    s.get.assert_not_called()


@pytest.mark.parametrize("status,msg", [
    (401, "Sem permissão para consultar o Jira."),
    (403, "Sem permissão para consultar o Jira."),
    (404, "Projeto não encontrado no Jira."),
    (400, "Projeto não encontrado no Jira."),
    (500, "Jira indisponível no momento."),
])
def test_erros_http(status, msg):
    c, _ = _client(_resp(status))
    with pytest.raises(JiraError) as e:
        c.backlog("HOR")
    assert e.value.reason == msg


@pytest.mark.parametrize("exc", [requests.Timeout(), requests.ConnectionError()])
def test_erros_de_rede(exc):
    c, _ = _client(exc)
    with pytest.raises(JiraError) as e:
        c.sprint_ativa("HOR")
    assert e.value.reason == "Jira indisponível no momento."


def test_registra_metricas(monkeypatch):
    calls = []
    monkeypatch.setattr(jc.metrics_collector, "record_tool_call",
                        lambda name, success=True, latency_ms=0.0, error=None: calls.append((name, success)))
    c, _ = _client(_resp(200, {"isLast": True, "issues": []}), _resp(500))
    c.backlog("HOR")
    with pytest.raises(JiraError):
        c.sprint_ativa("HOR")
    assert calls == [("jira_backlog", True), ("jira_sprint_ativa", False)]


def test_urls():
    c, _ = _client()
    assert c.board_url("HOR") == f"{BASE}/jira/software/projects/HOR/boards"
    assert c.project_url("HOR") == f"{BASE}/browse/HOR"


def test_get_jira_client_sem_config(monkeypatch):
    monkeypatch.setattr(jc, "_client", None)
    monkeypatch.setattr(jc.settings, "jira_url", None)
    with pytest.raises(JiraError) as e:
        jc.get_jira_client()
    assert e.value.reason == "Integração com o Jira não configurada."


def test_sem_mock_e_sem_jira_tools():
    assert importlib.util.find_spec("src.tools.jira_tools") is None
    assert not any("MOCK" in n.upper() for n in dir(jc))
