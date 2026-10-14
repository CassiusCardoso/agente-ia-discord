"""Testes offline: tarefas (autocomplete), prioridade, retry de campos e anexos."""

from unittest.mock import MagicMock

import pytest

from src.config import settings
from src.integrations.jira_client import JiraClient, JiraError, TarefaResumo

BASE = "https://sua-empresa.atlassian.net"

TIPOS = {"issueTypes": [{"id": "2", "name": "Tarefa", "subtask": False}]}


def _resp(status=200, payload=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload if payload is not None else {}
    return r


def _client(get=(), post=()):
    session = MagicMock()
    session.headers = {}
    session.get.side_effect = list(get)
    session.post.side_effect = list(post)
    return JiraClient(BASE, "a@b.com", "tok", session=session), session


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(settings, "jira_chamados_issue_type", None)


def _issues(*pares):
    return {"issues": [{"key": k, "fields": {"summary": s}} for k, s in pares]}


LISTA = _issues(("CH-1", "Corrigir autenticação"), ("CH-2", "Deploy em produção"),
                ("CH-3", "Revisar relatório"))


def test_tarefas_filtro_local_e_cache_unica_chamada():
    c, s = _client(get=[_resp(200, LISTA)])
    assert [t.key for t in c.tarefas_abertas_do_usuario("acc-1")] == ["CH-1", "CH-2", "CH-3"]
    assert [t.key for t in c.tarefas_abertas_do_usuario("acc-1", "AUTENTICACAO")] == ["CH-1"]
    assert [t.key for t in c.tarefas_abertas_do_usuario("acc-1", "ch-2")] == ["CH-2"]
    assert len(c.tarefas_abertas_do_usuario("acc-1", limite=2)) == 2
    assert s.get.call_count == 1
    kw = s.get.call_args.kwargs
    assert kw["timeout"] == 2.5
    assert kw["params"]["jql"].startswith('assignee = "acc-1" AND statusCategory != Done')
    assert "autent" not in kw["params"]["jql"]
    assert c.tarefas_abertas_do_usuario("acc-1")[0] == TarefaResumo(
        "CH-1", "Corrigir autenticação", f"{BASE}/browse/CH-1")


@pytest.mark.parametrize("acc", ["", "a b", 'x" OR 1=1', "a" * 129])
def test_tarefas_account_id_invalido(acc):
    c, s = _client()
    with pytest.raises(JiraError) as e:
        c.tarefas_abertas_do_usuario(acc)
    assert e.value.reason == "Usuário inválido."
    assert s.get.call_count == 0


def test_tarefa_em_cache_sem_rede():
    c, s = _client(get=[_resp(200, LISTA)])
    assert c.tarefa_em_cache("CH-2") is None
    c.tarefas_abertas_do_usuario("acc-1")
    assert c.tarefa_em_cache("CH-2").summary == "Deploy em produção"
    assert c.tarefa_em_cache("XX-9") is None
    assert s.get.call_count == 1


def test_obter_tarefa_ok_404_e_invalida():
    c, s = _client(get=[_resp(200, {"key": "AB-5", "fields": {"summary": "Algo"}}),
                        _resp(404)])
    assert c.obter_tarefa("AB-5") == TarefaResumo("AB-5", "Algo", f"{BASE}/browse/AB-5")
    assert c.obter_tarefa("AB-6") is None
    with pytest.raises(JiraError) as e:
        c.obter_tarefa("../x")
    assert e.value.reason == "Tarefa inválida."


def test_obter_tarefa_erro_servidor_propaga():
    c, _ = _client(get=[_resp(500)])
    with pytest.raises(JiraError):
        c.obter_tarefa("AB-5")


PRIOS = [{"id": "1", "name": "Highest"}, {"id": "2", "name": "High"},
         {"id": "3", "name": "Medium"}, {"id": "4", "name": "Low"}]
PRIOS_PT = [{"id": "10", "name": "Alta"}, {"id": "11", "name": "Média"},
            {"id": "12", "name": "Baixa"}]


@pytest.mark.parametrize("lista,prio,esperado", [
    (PRIOS, "alta", "2"), (PRIOS, "normal", "3"), (PRIOS, "baixa", "4"),
    (PRIOS_PT, "alta", "10"), (PRIOS_PT, "normal", "11"), (PRIOS_PT, "baixa", "12"),
])
def test_prioridade_mapeada(lista, prio, esperado):
    c, s = _client(get=[_resp(200, TIPOS), _resp(200, lista)], post=[_resp(201, {"key": "CH-9"})])
    c.criar_chamado("CH", "t", "d", "j", prioridade=prio)
    assert s.post.call_args.kwargs["json"]["fields"]["priority"] == {"id": esperado}


def test_prioridade_ausente_ou_sem_correspondencia_ignorada():
    c, s = _client(get=[_resp(200, TIPOS), _resp(200, [{"id": "9", "name": "Urgentíssima"}])],
                   post=[_resp(201, {"key": "CH-9"}), _resp(201, {"key": "CH-10"})])
    c.criar_chamado("CH", "t", "d", "j", prioridade="alta")
    assert "priority" not in s.post.call_args.kwargs["json"]["fields"]
    c.criar_chamado("CH", "t", "d", "j")
    assert "priority" not in s.post.call_args.kwargs["json"]["fields"]
    assert s.get.call_count == 2  # tipos + prioridades (cacheada); sem prioridade não consulta


def test_labels_sanitizadas():
    c, s = _client(get=[_resp(200, TIPOS)], post=[_resp(201, {"key": "CH-9"})])
    c.criar_chamado("CH", "t", "d", "j", labels=["Revisão de Código", "bug!", "bug", " "])
    assert s.post.call_args.kwargs["json"]["fields"]["labels"] == ["revisao-de-codigo", "bug"]


def test_retry_400_remove_priority_e_labels_com_info_na_descricao():
    erro = _resp(400, {"errors": {"priority": "x", "labels": "y"}})
    c, s = _client(get=[_resp(200, TIPOS), _resp(200, PRIOS)],
                   post=[erro, _resp(201, {"key": "CH-3"})])
    r = c.criar_chamado("CH", "t", "desc", "joyce", "nat", "Natália",
                        labels=["bug"], prioridade="alta")
    assert r.key == "CH-3"
    assert s.post.call_count == 2
    f = s.post.call_args.kwargs["json"]["fields"]
    assert "priority" not in f and "labels" not in f
    assert f["reporter"] == {"accountId": "nat"}  # não recusado, mantido
    textos = [p["content"][0]["text"] for p in f["description"]["content"] if p["content"]]
    assert textos == ["Urgência: Alta", "Etiquetas: bug", "desc"]


def test_retry_400_apenas_um():
    erro = _resp(400, {"errors": {"priority": "x"}})
    c, s = _client(get=[_resp(200, TIPOS), _resp(200, PRIOS)], post=[erro, erro])
    with pytest.raises(JiraError):
        c.criar_chamado("CH", "t", "d", "j", prioridade="alta")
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
