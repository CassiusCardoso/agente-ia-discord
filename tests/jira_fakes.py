"""Helpers compartilhados pelos testes offline do cliente Jira (sessão HTTP falsa)."""

from unittest.mock import MagicMock

from src.integrations.jira_client import JiraClient

BASE = "https://sua-empresa.atlassian.net"


def fake_resp(status=200, payload=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload if payload is not None else {}
    return r


def fake_client(get=(), post=(), put=()):
    session = MagicMock()
    session.headers = {}
    session.get.side_effect = list(get)
    session.post.side_effect = list(post)
    session.put.side_effect = list(put)
    return JiraClient(BASE, "a@b.com", "tok", session=session), session
