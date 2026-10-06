from datetime import datetime, timedelta, timezone

import pytest

from src.integrations.github.store import GitHubStore
from src.integrations.github.webhook import GitHubEvent

NOW = datetime(2026, 10, 2, 12, 30, tzinfo=timezone.utc)


def make(delivery, type, action=None, hours_ago=1, repo="api", actor="cassius", **meta):
    ts = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return GitHubEvent(None, delivery, type, action, repo, actor, None, "t", "u", ts, meta)


@pytest.fixture
def store(tmp_path):
    return GitHubStore(str(tmp_path / "gh.db"))


def test_insert_deduplica(store):
    first = store.insert(make("d1", "push", commits=1))
    assert first.id and store.insert(make("d1", "push")) is None


def test_summary_kpis_e_prev(store):
    store.insert(make("1", "push", commits=3))
    store.insert(make("2", "push", commits=2, hours_ago=30))  # janela anterior
    store.insert(make("3", "pull_request", "opened", number=1))
    store.insert(make("4", "workflow_run", "completed", conclusion="success", name="CI", duration_s=60))
    store.insert(make("5", "workflow_run", "completed", conclusion="failure", name="CI", duration_s=120))
    s = store.summary("24h", now=NOW)
    assert s["kpis"]["commits"]["value"] == 3 and s["kpis"]["commits"]["prev"] == 2
    assert len(s["kpis"]["commits"]["spark"]) == 12
    assert s["kpis"]["ci_success_rate"]["value"] == 50.0
    assert s["ci"]["p50_duration_s"] == 90
    assert s["ci"]["workflows"] == [{"name": "CI", "success": 1, "failure": 1}]
    assert len(s["timeline"]["buckets"]) == 24 and sum(s["timeline"]["series"]["push"]) == 1
    assert len(s["heatmap"]) == 7 and s["heatmap"][-1]["date"] == "2026-10-02"
    assert s["repos"] == ["api"]


def test_pr_stats(store):
    merged = dict(created_at="2026-10-02T00:00:00Z", merged_at="2026-10-02T06:00:00Z")
    store.insert(make("1", "pull_request", "opened", number=1))
    store.insert(make("2", "pull_request", "opened", number=2))
    store.insert(make("3", "pull_request_review", "submitted", number=2))
    store.insert(make("4", "pull_request", "opened", number=3))
    store.insert(make("5", "pull_request", "merged", hours_ago=0, number=3, **merged))
    stats = store.summary("24h", now=NOW)["pr_stats"]
    assert stats == {"open": 2, "in_review": 1, "merged": 1, "avg_merge_hours": 6.0}


def test_filtro_repo_events_e_prune(store):
    store.insert(make("1", "push", repo="a", commits=1))
    store.insert(make("2", "push", repo="b", commits=5))
    assert store.summary("24h", repo="a", now=NOW)["kpis"]["commits"]["value"] == 1
    assert [e.repo for e in store.events(repo="b")] == ["b"]
    assert len(store.since_id(1)) == 1
    store.insert(make("old", "push", hours_ago=24 * 40))
    assert store.prune(30) == 1


BRT = timezone(timedelta(hours=-3))


def at(delivery, local, type, action=None, actor="cassius", **meta):
    ts = local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return GitHubEvent(None, delivery, type, action, "api", actor, f"https://a/{actor}", "t", "u", ts, meta)


def test_day_agrega_por_pessoa_e_tipo(store):
    d = datetime(2026, 10, 2, 10, 0, tzinfo=BRT)
    store.insert(at("1", d, "push", actor="ana", commits=3))
    store.insert(at("2", d + timedelta(hours=1), "push", actor="ana", commits=2))
    store.insert(at("3", d + timedelta(hours=2), "pull_request", "opened", actor="bia", number=1))
    store.insert(at("4", d + timedelta(hours=3), "workflow_run", "completed", actor="bia", conclusion="failure"))
    store.insert(at("5", d + timedelta(hours=4), "push", actor="dependabot[bot]", commits=1))

    day = store.day(d.replace(hour=0), d.replace(hour=0) + timedelta(days=1))
    assert day["totals"]["commits"] == 6 and day["totals"]["pushes"] == 3
    assert day["totals"]["prs_opened"] == 1 and day["totals"]["ci_fail"] == 1
    assert [m["actor"] for m in day["members"]] == ["bia", "ana"]  # mais recente primeiro, sem o bot
    ana = day["members"][1]
    assert ana["counts"]["commits"] == 5 and ana["avatar"] == "https://a/ana" and len(ana["recent"]) == 2
    assert len(day["events"]) == 5 and day["events"][0]["actor"] == "dependabot[bot]"


def test_day_respeita_fuso_de_sao_paulo(store):
    start = datetime(2026, 10, 2, 0, 0, tzinfo=BRT)
    end = start + timedelta(days=1)
    store.insert(at("1", datetime(2026, 10, 2, 23, 30, tzinfo=BRT), "push", commits=1))  # 02:30 UTC do dia 3
    store.insert(at("2", datetime(2026, 10, 3, 0, 30, tzinfo=BRT), "push", commits=1))
    assert store.day(start, end)["totals"]["pushes"] == 1
    assert store.day(end, end + timedelta(days=1))["totals"]["pushes"] == 1
