"""Testes offline do menu Jira (formatação pura, custom_id, selects e callbacks)."""

import asyncio
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from src.bot import jira_views as jv

try:  # dataclasses reais do Agente 1
    from src.integrations.jira_client import (
        BacklogResult, JiraError, JiraIssue, JiraProject, SprintInfo,
    )
    REAL = True
except ImportError:  # pragma: no cover
    from dataclasses import dataclass
    from typing import Optional
    REAL = False
    JiraError = jv.JiraError

    @dataclass(frozen=True)
    class JiraProject:
        key: str
        name: str

    @dataclass(frozen=True)
    class JiraIssue:
        key: str
        summary: str
        status_name: str
        status_category: str
        is_blocked: bool
        assignee_first_name: Optional[str]
        url: str

    @dataclass(frozen=True)
    class SprintInfo:
        name: str
        start: Optional[datetime]
        end: Optional[datetime]
        issues: list

    @dataclass(frozen=True)
    class BacklogResult:
        issues: list
        truncated: bool


def issue(n=1, cat="new", blocked=False, who="Joyce", summary="Tarefa de teste"):
    return JiraIssue(
        key=f"HOR-{n}", summary=summary, status_name="X", status_category=cat,
        is_blocked=blocked, assignee_first_name=who, url=f"https://x.atlassian.net/browse/HOR-{n}",
    )


def dt(d, m, y=2026):
    return datetime(y, m, d, 12, tzinfo=timezone.utc)


# ---------------------------------------------------------------- sprint
def test_issue_line_formato_e_sem_responsavel():
    line = jv.format_issue_line(issue(186, "indeterminate", blocked=True, who="Joyce", summary="Ajustes"))
    assert line == "🔴 [HOR-186](https://x.atlassian.net/browse/HOR-186)  Ajustes — Joyce"
    assert jv.format_issue_line(issue(2, who=None)).endswith("— sem responsável")


def test_titulo_truncado_50():
    t = "A" * 80
    out = jv.truncate_title(t)
    assert len(out) == 50 and out.endswith("…")
    assert jv.truncate_title("curto") == "curto"


def test_escape_markdown_no_titulo():
    line = jv.format_issue_line(issue(1, summary="x](http://evil) @everyone *a*"))
    assert "](http://evil)" not in line.replace("\\]", "")
    assert "\\@everyone" in line


def test_ordem_contagens_e_impedimento_separado():
    issues = [
        issue(1, "done"), issue(2, "new"), issue(3, "indeterminate"),
        issue(4, "indeterminate", blocked=True), issue(5, "indeterminate"),
    ]
    sp = SprintInfo("2609d", dt(28, 9), dt(29, 9), issues)
    v = jv.format_sprint("Horical", sp, "https://board", today=date(2026, 9, 29))
    assert v.title == "Horical · Sprint 2609d"
    lines = v.description.split("\n")
    assert lines[0] == "28/09 → 29/09"  # não atrasada no último dia
    assert lines[1] == "🔵 1 pendente · 🟡 2 em andamento · 🔴 1 impedimento · ✅ 1 concluído"
    emojis = [l[0] for l in lines[3:]]
    assert emojis == ["🔴", "🟡", "🟡", "🔵", "✅"]


def test_atraso_com_today_injetado():
    sp = SprintInfo("s", dt(28, 9), dt(29, 9), [])
    assert "⚠️ atrasada 2 dias" in jv.sprint_date_line(sp, date(2026, 10, 1))
    assert "atrasada 1 dia" in jv.sprint_date_line(sp, date(2026, 9, 30))
    assert "atrasada" not in jv.sprint_date_line(sp, date(2026, 9, 29))


def test_corte_em_10_com_mais_n():
    sp = SprintInfo("s", dt(1, 9), dt(30, 9), [issue(i) for i in range(13)])
    v = jv.format_sprint("P", sp, "https://board", today=date(2026, 9, 10))
    body = v.description.split("\n\n", 1)[1].split("\n")
    assert len(body) == 11
    assert body[-1] == "[+3 no Jira](https://board)"


def test_sem_sprint_ativa():
    assert jv.no_sprint_message("Horical") == "Nenhuma sprint ativa em Horical."


def test_sem_markdown_de_tabela():
    sp = SprintInfo("s", dt(1, 9), dt(30, 9), [issue(i) for i in range(3)])
    assert "|" not in jv.format_sprint("P", sp, "u", today=date(2026, 9, 2)).description


# --------------------------------------------------------------- backlog
def test_backlog_paginacao():
    issues = [issue(i) for i in range(37)]
    p0 = jv.format_backlog_page("Horical", issues, False, "https://p", 0, "10")
    assert p0.title == "Horical · Backlog — 37 tarefas"
    assert p0.pages == 4 and p0.description.endswith("Mostrando 1–10 de 37")
    p3 = jv.format_backlog_page("Horical", issues, False, "https://p", 3, "10")
    assert p3.description.endswith("Mostrando 31–37 de 37")
    clamp = jv.format_backlog_page("Horical", issues, False, "https://p", 99, "10")
    assert clamp.page == 3


def test_backlog_todas_respeita_4096():
    issues = [issue(i, summary="T" * 60) for i in range(500)]
    bp = jv.format_backlog_page("H", issues, True, "https://p", 0, "all")
    assert len(bp.description) <= jv.EMBED_DESC_LIMIT
    assert bp.shown < 500
    assert f"[+{500 - bp.shown} — ver todas no Jira](https://p)" in bp.description
    assert ">500" in bp.title and "de >500" in bp.description


def test_backlog_todas_cabe_tudo_sem_mais():
    bp = jv.format_backlog_page("H", [issue(i) for i in range(5)], False, "https://p", 0, "all")
    assert bp.shown == 5 and "ver todas" not in bp.description


def test_backlog_vazio():
    bp = jv.format_backlog_page("H", [], False, "u")
    assert bp.description == "Backlog vazio."


# ------------------------------------------------------------- custom_id
def test_build_parse_roundtrip():
    assert jv.parse_custom_id(jv.build_sprint_id("HOR")) == jv.ParsedId("sprint", key="HOR")
    assert jv.parse_custom_id(jv.build_backlog_id("HOR", 2, "all")) == jv.ParsedId("backlog", key="HOR", page=2, size="all")
    assert jv.parse_custom_id("jira:projetos").action == "projetos"
    assert jv.parse_custom_id(jv.build_select_id(1)).index == 1


@pytest.mark.parametrize("bad", [
    "jira:sprint:hor", "jira:sprint:1HOR", "jira:sprint:HOR;DROP", "jira:sprint:HOR ", "jira:sprint:",
    "jira:sprint:ABCDEFGHIJK", "jira:backlog:HOR:-1:10", "jira:backlog:HOR:x:10",
    "jira:backlog:HOR:1:20", "jira:backlog:HOR:99999:10", "jira:backlog:HOR:1:10\n", "jira:select:9",
    "jira:sprint:HOR\n", "jira:outra", "", "x" * 200, "jira:backlog:HOR:١:10",
])
def test_parse_invalidos(bad):
    assert jv.parse_custom_id(bad) is None


def test_build_rejeita_invalidos():
    with pytest.raises(ValueError):
        jv.build_sprint_id("a b")
    with pytest.raises(ValueError):
        jv.build_backlog_id("HOR", -1)
    with pytest.raises(ValueError):
        jv.build_backlog_id("HOR", 0, "99")


# ---------------------------------------------------------------- selects
def test_selects_mais_de_25_projetos():
    projects = [JiraProject(f"P{i:02d}", f"Projeto {i:02d}") for i in range(60)]
    view, omitted = jv.build_projects_view(projects)
    selects = [c for c in view.children if isinstance(c.item, discord.ui.Select)]
    assert len(selects) == 3 and omitted == 0
    assert all(len(s.item.options) <= 25 for s in selects)
    assert [s.item.custom_id for s in selects] == ["jira:select:0", "jira:select:1", "jira:select:2"]
    vals = [o.value for s in selects for o in s.item.options]
    assert len(vals) == 60 and len(set(vals)) == 60


def test_selects_17_projetos_um_select_e_limite_maximo():
    view, _ = jv.build_projects_view([JiraProject(f"P{i}", f"N{i}") for i in range(17)])
    assert len(view.children) == 1
    view, omitted = jv.build_projects_view([JiraProject(f"P{i}", f"N{i}") for i in range(130)])
    assert len(view.children) == 5 and omitted == 5


def test_views_sem_custom_id_duplicado():
    page = jv.BacklogPage("t", "d", 0, 4, 10)
    for size in ("10", "all"):
        v = jv.build_backlog_view("HOR", page, size, "https://p")
        ids = [c.item.custom_id for c in v.children if getattr(c, "item", None) and c.item.custom_id]
        assert len(ids) == len(set(ids))
    v = jv.build_sprint_view("HOR", "https://board")
    assert len(v.children) == 4


# -------------------------------------------------------------- callbacks
def fake_interaction(values=None):
    it = MagicMock()
    it.response.is_done.return_value = False
    it.response.defer = AsyncMock()
    it.response.send_message = AsyncMock()
    it.followup.send = AsyncMock()
    it.edit_original_response = AsyncMock()
    it.data = {"values": values or []}
    return it


class FakeClient:
    def __init__(self, sprint=None, backlog=None, error=None, projects=None):
        self._s, self._b, self._e = sprint, backlog, error
        self._p = projects if projects is not None else [JiraProject("HOR", "Horical")]

    def _maybe(self):
        if self._e:
            raise self._e

    def listar_projetos(self):
        self._maybe()
        return self._p

    def sprint_ativa(self, k):
        self._maybe()
        return self._s

    def backlog(self, k):
        self._maybe()
        return self._b

    def board_url(self, k):
        return f"https://x/board/{k}"

    def project_url(self, k):
        return f"https://x/proj/{k}"


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_callback_sprint_edita_mensagem(monkeypatch):
    sp = SprintInfo("2609d", dt(1, 9), dt(2, 9), [issue(1)])
    monkeypatch.setattr(jv, "get_jira_client", lambda: FakeClient(sprint=sp))
    it = fake_interaction()
    run(jv.show_sprint(it, "HOR"))
    it.response.defer.assert_awaited_once()
    kw = it.edit_original_response.await_args.kwargs
    assert kw["embed"].title.endswith("Horical · Sprint 2609d")
    assert not it.followup.send.await_count


def test_callback_sem_sprint_mantem_botoes(monkeypatch):
    monkeypatch.setattr(jv, "get_jira_client", lambda: FakeClient(sprint=None))
    it = fake_interaction()
    run(jv.show_sprint(it, "HOR"))
    kw = it.edit_original_response.await_args.kwargs
    assert "Nenhuma sprint ativa em Horical." in kw["embed"].description
    assert len(kw["view"].children) == 4


def test_erro_jira_mostra_reason(monkeypatch):
    monkeypatch.setattr(jv, "get_jira_client", lambda: FakeClient(error=JiraError("Jira fora do ar.")))
    it = fake_interaction()
    run(jv.show_sprint(it, "HOR"))
    assert "Jira fora do ar." in it.edit_original_response.await_args.kwargs["embed"].description


def test_erro_inesperado_mensagem_generica(monkeypatch):
    monkeypatch.setattr(jv, "get_jira_client", lambda: FakeClient(error=RuntimeError("segredo interno")))
    it = fake_interaction()
    run(jv.show_backlog(it, "HOR"))
    desc = it.edit_original_response.await_args.kwargs["embed"].description
    assert desc == jv.GENERIC_ERROR and "segredo" not in desc


def test_open_menu_publico_nova_mensagem(monkeypatch):
    monkeypatch.setattr(jv, "get_jira_client", lambda: FakeClient())
    it = fake_interaction()
    run(jv.open_menu(it))
    it.response.defer.assert_awaited_once_with()  # sem ephemeral
    kw = it.followup.send.await_args.kwargs
    assert "ephemeral" not in kw and kw["embed"].title.endswith("Jira · Projetos")


def test_select_callback_valida_valor(monkeypatch):
    monkeypatch.setattr(jv, "get_jira_client", lambda: FakeClient(sprint=None))
    item = jv.ProjetoSelect(0, [JiraProject("HOR", "Horical")])
    bad = fake_interaction(values=["hor;x"])
    run(item.callback(bad))
    bad.response.send_message.assert_awaited_once()
    ok = fake_interaction(values=["HOR"])
    run(item.callback(ok))
    ok.edit_original_response.assert_awaited_once()


def test_backlog_callback_paginacao(monkeypatch):
    bl = BacklogResult([issue(i) for i in range(25)], False)
    monkeypatch.setattr(jv, "get_jira_client", lambda: FakeClient(backlog=bl))
    it = fake_interaction()
    run(jv.show_backlog(it, "HOR", 2, "10"))
    kw = it.edit_original_response.await_args.kwargs
    assert kw["embed"].description.endswith("Mostrando 21–25 de 25")
    assert kw["embed"].title.startswith("🏢 Horical · Backlog — 25 tarefas")
