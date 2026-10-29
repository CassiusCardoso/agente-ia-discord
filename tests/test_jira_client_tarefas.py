"""Testes offline: criação do chamado (labels, retry de campos), mover para sprint e anexos."""

import pytest

from src.config import settings
from src.integrations.jira_client import JiraError
from tests.jira_fakes import BASE, fake_client as _client, fake_resp as _resp


TIPOS = {"issueTypes": [{"id": "2", "name": "Tarefa", "subtask": False}]}


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(settings, "jira_chamados_issue_type", None)


def test_criar_chamado_nao_envia_prioridade():
    c, s = _client(get=[_resp(200, TIPOS)], post=[_resp(201, {"key": "CH-9"})])
    c.criar_chamado("CH", "t", "d", "j", labels=["chamado"])
    f = s.post.call_args.kwargs["json"]["fields"]
    assert "priority" not in f and f["labels"] == ["chamado"]
    assert s.get.call_count == 1  # só os tipos; nada de /priority


def test_mover_para_sprint_usa_api_agile():
    c, s = _client(post=[_resp(204)])
    c.mover_para_sprint(42, "CH-1")
    assert s.post.call_args.args[0] == f"{BASE}/rest/agile/1.0/sprint/42/issue"
    assert s.post.call_args.kwargs["json"] == {"issues": ["CH-1"]}


def test_mover_para_sprint_erro_e_chave_invalida():
    c, _ = _client(post=[_resp(403)])
    with pytest.raises(JiraError):
        c.mover_para_sprint(42, "CH-1")
    c, s = _client()
    with pytest.raises(JiraError):
        c.mover_para_sprint(42, "bad")
    s.post.assert_not_called()


def test_labels_sanitizadas():
    c, s = _client(get=[_resp(200, TIPOS)], post=[_resp(201, {"key": "CH-9"})])
    c.criar_chamado("CH", "t", "d", "j", labels=["Revisão de Código", "bug!", "bug", " "])
    assert s.post.call_args.kwargs["json"]["fields"]["labels"] == ["revisao-de-codigo", "bug"]


def test_retry_400_remove_reporter_e_labels_com_info_na_descricao():
    erro = _resp(400, {"errors": {"reporter": "x", "labels": "y"}})
    c, s = _client(get=[_resp(200, TIPOS)], post=[erro, _resp(201, {"key": "CH-3"})])
    r = c.criar_chamado("CH", "t", "desc", "joyce", "nat", "Natália", labels=["bug"])
    assert r.key == "CH-3"
    assert s.post.call_count == 2
    f = s.post.call_args.kwargs["json"]["fields"]
    assert "reporter" not in f and "labels" not in f
    textos = [p["content"][0]["text"] for p in f["description"]["content"] if p["content"]]
    assert textos == ["Solicitante: Natália", "Etiquetas: bug", "desc"]


def test_retry_400_apenas_um():
    erro = _resp(400, {"errors": {"labels": "x"}})
    c, s = _client(get=[_resp(200, TIPOS)], post=[erro, erro])
    with pytest.raises(JiraError):
        c.criar_chamado("CH", "t", "d", "j", labels=["bug"])
    assert s.post.call_count == 2


def test_anexar_multipart_header_no_check():
    c, s = _client(post=[_resp(200, [{"id": "1"}, {"id": "2"}])])
    n = c.anexar("CH-1", [("../../a b.png", b"x", "image/png"), ("l.txt", b"y", "text/plain")])
    assert n == 2
    args, kw = s.post.call_args
    assert args[0] == f"{BASE}/rest/api/3/issue/CH-1/attachments"
    assert kw["headers"] == {"X-Atlassian-Token": "no-check"}
    assert "json" not in kw
    assert kw["files"][0] == ("file", ("a b.png", b"x", "image/png"))
    assert kw["files"][1][0] == "file"


def test_anexar_vazio_nao_chama():
    c, s = _client()
    assert c.anexar("CH-1", []) == 0
    assert s.post.call_count == 0


def test_anexar_erros():
    c, _ = _client(post=[_resp(413)])
    with pytest.raises(JiraError) as e:
        c.anexar("CH-1", [("a", b"x", "text/plain")])
    assert e.value.reason == "Arquivo grande demais para o Jira."
    c, _ = _client(post=[_resp(500)])
    with pytest.raises(JiraError) as e:
        c.anexar("CH-1", [("a", b"x", "text/plain")])
    assert e.value.reason == "Não consegui anexar os arquivos no Jira."
    c, _ = _client()
    with pytest.raises(JiraError):
        c.anexar("bad", [("a", b"x", "text/plain")])
