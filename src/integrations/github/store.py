"""Persistência (SQLite) e agregações dos eventos do GitHub.

Os métodos são síncronos; quem chama no event loop usa `asyncio.to_thread`.
As agregações carregam as linhas da janela e contam em Python: o volume é pequeno
(retenção de 30 dias) e o código fica bem mais simples que SQL com vários GROUP BY.
"""

import json
import logging
import os
import sqlite3
import statistics
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Optional

from src.config import settings
from src.integrations.github.webhook import GitHubEvent, parse_ts

logger = logging.getLogger(__name__)

# janela -> (duração total, tamanho do bucket)
WINDOWS = {
    "1h": (timedelta(hours=1), timedelta(minutes=5)),
    "24h": (timedelta(hours=24), timedelta(hours=1)),
    "7d": (timedelta(days=7), timedelta(hours=6)),
    "30d": (timedelta(days=30), timedelta(days=1)),
}
DEFAULT_WINDOW = "24h"
SPARK_POINTS = 12
TIMELINE_GROUPS = ("push", "pull_request", "issues", "workflow_run", "release")

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id TEXT UNIQUE,
    type TEXT NOT NULL,
    action TEXT,
    repo TEXT,
    actor TEXT,
    actor_avatar TEXT,
    title TEXT,
    url TEXT,
    ts TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_repo ON events(repo);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(type);
"""


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _row_to_event(row: sqlite3.Row) -> GitHubEvent:
    return GitHubEvent(
        id=row["id"], delivery_id=row["delivery_id"], type=row["type"], action=row["action"],
        repo=row["repo"], actor=row["actor"], actor_avatar=row["actor_avatar"],
        title=row["title"], url=row["url"], ts=row["ts"], meta=json.loads(row["meta"] or "{}"),
    )


def _kpis(events: list[GitHubEvent]) -> dict:
    """Os 7 KPIs sobre uma lista de eventos."""
    count = Counter((e.type, e.action) for e in events)
    ci = [e.meta.get("conclusion") for e in events if e.type == "workflow_run"]
    ok, bad = ci.count("success"), ci.count("failure")
    return {
        "commits": sum(e.meta.get("commits") or 0 for e in events if e.type == "push"),
        "prs_opened": count[("pull_request", "opened")],
        "prs_merged": count[("pull_request", "merged")],
        "issues_opened": count[("issues", "opened")],
        "issues_closed": count[("issues", "closed")],
        "ci_success_rate": round(100 * ok / (ok + bad), 1) if ok + bad else None,
        "contributors": len({e.actor for e in events if e.actor}),
    }


def _day_counts(events: list[GitHubEvent]) -> dict:
    """Contadores do dia (totais ou de uma pessoa)."""
    count = Counter((e.type, e.action) for e in events)
    ci = [e.meta.get("conclusion") for e in events if e.type == "workflow_run"]
    return {
        "commits": sum(e.meta.get("commits") or 0 for e in events if e.type == "push"),
        "pushes": sum(1 for e in events if e.type == "push"),
        "prs_opened": count[("pull_request", "opened")],
        "merges": count[("pull_request", "merged")],
        "reviews": sum(1 for e in events if e.type == "pull_request_review"),
        "issues": count[("issues", "opened")],
        "ci_ok": ci.count("success"),
        "ci_fail": ci.count("failure"),
        "releases": sum(1 for e in events if e.type == "release"),
    }


def _slice_events(events: list[GitHubEvent], start: datetime, span: timedelta, parts: int) -> list[list[GitHubEvent]]:
    """Distribui os eventos em `parts` fatias iguais de [start, start+span)."""
    slices: list[list[GitHubEvent]] = [[] for _ in range(parts)]
    for e in events:
        t = parse_ts(e.ts)
        i = int((t - start) / span * parts)
        if 0 <= i < parts:
            slices[i].append(e)
    return slices


class GitHubStore:
    def __init__(self, path: str):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)

    def _query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def insert(self, ev: GitHubEvent) -> Optional[GitHubEvent]:
        """Grava o evento; devolve None se o `delivery_id` já existia."""
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO events (delivery_id, type, action, repo, actor, actor_avatar,"
                " title, url, ts, meta) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (ev.delivery_id, ev.type, ev.action, ev.repo, ev.actor, ev.actor_avatar,
                 ev.title, ev.url, ev.ts, json.dumps(ev.meta)),
            )
            self._db.commit()
            if cur.rowcount == 0:
                return None
            return ev.with_id(cur.lastrowid)

    def events(self, before: Optional[int] = None, type: Optional[str] = None,
               repo: Optional[str] = None, limit: int = 50) -> list[GitHubEvent]:
        """Mais recentes primeiro. `before` pagina por id."""
        where, params = [], []
        for clause, value in (("id < ?", before), ("type = ?", type), ("repo = ?", repo)):
            if value is not None:
                where.append(clause)
                params.append(value)
        sql = "SELECT * FROM events" + (" WHERE " + " AND ".join(where) if where else "")
        rows = self._query(sql + " ORDER BY id DESC LIMIT ?", (*params, max(1, min(limit, 200))))
        return [_row_to_event(r) for r in rows]

    def since_id(self, last_id: int, limit: int = 200) -> list[GitHubEvent]:
        """Eventos com id > last_id, do mais antigo ao mais novo (replay do SSE)."""
        rows = self._query("SELECT * FROM events WHERE id > ? ORDER BY id ASC LIMIT ?", (last_id, limit))
        return [_row_to_event(r) for r in rows]

    def prune(self, retention_days: int) -> int:
        cutoff = _iso(datetime.now(timezone.utc) - timedelta(days=retention_days))
        with self._lock:
            cur = self._db.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self._db.commit()
            return cur.rowcount

    def _since(self, ts: str, repo: Optional[str]) -> list[GitHubEvent]:
        sql, params = "SELECT * FROM events WHERE ts >= ?", [ts]
        if repo:
            sql += " AND repo = ?"
            params.append(repo)
        return [_row_to_event(r) for r in self._query(sql + " ORDER BY ts, id", tuple(params))]

    def summary(self, window: str = DEFAULT_WINDOW, repo: Optional[str] = None,
                now: Optional[datetime] = None) -> dict:
        if window not in WINDOWS:
            window = DEFAULT_WINDOW
        span, bucket = WINDOWS[window]
        now = now or datetime.now(timezone.utc)
        n_buckets = int(span / bucket)
        # buckets alinhados ao relógio; o último contém "agora"
        bucket_s = int(bucket.total_seconds())
        last_start = datetime.fromtimestamp(now.timestamp() // bucket_s * bucket_s, timezone.utc)
        start = last_start - bucket * (n_buckets - 1)
        end = last_start + bucket
        prev_start = start - span

        week_start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        earliest = min(prev_start, week_start)
        loaded = self._since(_iso(earliest), repo)

        def between(a: datetime, b: datetime) -> list[GitHubEvent]:
            return [e for e in loaded if a <= parse_ts(e.ts) < b]

        events = between(start, end)
        prev = between(prev_start, start)

        kpis = {}
        current, previous = _kpis(events), _kpis(prev)
        spark_kpis = [_kpis(s) for s in _slice_events(events, start, span, SPARK_POINTS)]
        for name in current:
            kpis[name] = {"value": current[name], "prev": previous[name],
                          "spark": [k[name] for k in spark_kpis]}

        series = {g: [0] * n_buckets for g in (*TIMELINE_GROUPS, "other")}
        for i, bucket_events in enumerate(_slice_events(events, start, span, n_buckets)):
            for e in bucket_events:
                series[e.type if e.type in TIMELINE_GROUPS else "other"][i] += 1

        return {
            "window": window,
            "generated_at": _iso(now),
            "kpis": kpis,
            "timeline": {"buckets": [_iso(start + bucket * i) for i in range(n_buckets)], "series": series},
            "heatmap": self._heatmap(loaded, week_start),
            "pr_stats": self._pr_stats(events, repo),
            "ci": self._ci(events),
            "top_repos": [{"repo": r, "count": c} for r, c in
                          Counter(e.repo for e in events if e.repo).most_common(8)],
            "top_contributors": self._top_contributors(events),
            "releases": self._releases(repo),
            "repos": [r["repo"] for r in self._query(
                "SELECT DISTINCT repo FROM events WHERE repo IS NOT NULL ORDER BY repo")],
            "recent": [e.to_dict() for e in self.events(repo=repo, limit=50)],
        }

    def day(self, start_utc: datetime, end_utc: datetime) -> dict:
        """Eventos de [start_utc, end_utc) agregados por tipo e por pessoa (sem bots nos membros)."""
        rows = self._query("SELECT * FROM events WHERE ts >= ? AND ts < ? ORDER BY ts, id",
                           (_iso(start_utc.astimezone(timezone.utc)), _iso(end_utc.astimezone(timezone.utc))))
        events = [_row_to_event(r) for r in rows]

        by_actor: dict[str, list[GitHubEvent]] = {}
        for e in events:
            if e.actor and not e.actor.endswith("[bot]"):
                by_actor.setdefault(e.actor, []).append(e)
        members = [{
            "actor": actor,
            "avatar": next((e.actor_avatar for e in reversed(actor_events) if e.actor_avatar), None),
            "last_ts": actor_events[-1].ts,
            "counts": _day_counts(actor_events),
            "recent": [e.to_dict() for e in reversed(actor_events[-3:])],
        } for actor, actor_events in by_actor.items()]
        members.sort(key=lambda m: m["last_ts"], reverse=True)

        return {
            "totals": _day_counts(events),
            "members": members,
            "events": [e.to_dict() for e in reversed(events)],
        }

    @staticmethod
    def _heatmap(loaded: list[GitHubEvent], week_start: datetime) -> list[dict]:
        days = [{"date": (week_start + timedelta(days=i)).strftime("%Y-%m-%d"), "hours": [0] * 24}
                for i in range(7)]
        for e in loaded:
            t = parse_ts(e.ts)
            day = (t - week_start).days
            if 0 <= day < 7:
                days[day]["hours"][t.hour] += 1
        return days

    def _pr_stats(self, events: list[GitHubEvent], repo: Optional[str]) -> dict:
        sql = "SELECT * FROM events WHERE type IN ('pull_request', 'pull_request_review')"
        rows = self._query(sql + (" AND repo = ?" if repo else "") + " ORDER BY ts, id", (repo,) if repo else ())
        latest: dict[tuple, str] = {}
        reviewed: set[tuple] = set()
        for e in map(_row_to_event, rows):
            key = (e.repo, e.meta.get("number"))
            if e.type == "pull_request":
                latest[key] = e.action
            else:
                reviewed.add(key)
        open_prs = [k for k, action in latest.items() if action in ("opened", "reopened", "ready_for_review")]

        merged = [e for e in events if e.type == "pull_request" and e.action == "merged"]
        hours = []
        for e in merged:
            created, done = parse_ts(e.meta.get("created_at")), parse_ts(e.meta.get("merged_at"))
            if created and done:
                hours.append((done - created).total_seconds() / 3600)
        return {
            "open": len(open_prs),
            "in_review": sum(1 for k in open_prs if k in reviewed),
            "merged": len(merged),
            "avg_merge_hours": round(sum(hours) / len(hours), 1) if hours else None,
        }

    @staticmethod
    def _ci(events: list[GitHubEvent]) -> dict:
        runs = [e for e in events if e.type == "workflow_run"]
        workflows: dict[str, dict] = {}
        ok = bad = 0
        for e in runs:
            outcome = e.meta.get("conclusion")
            wf = workflows.setdefault(e.meta.get("name") or e.title or "?", {"success": 0, "failure": 0})
            if outcome in wf:
                wf[outcome] += 1
                ok += outcome == "success"
                bad += outcome == "failure"
        durations = [e.meta["duration_s"] for e in runs if e.meta.get("duration_s") is not None]
        by_volume = sorted(workflows.items(), key=lambda kv: -(kv[1]["success"] + kv[1]["failure"]))
        return {
            "success": ok,
            "failure": bad,
            "rate": round(100 * ok / (ok + bad), 1) if ok + bad else None,
            "p50_duration_s": statistics.median(durations) if durations else None,
            "workflows": [{"name": name, **counts} for name, counts in by_volume[:8]],
            "recent": [{"name": e.meta.get("name") or e.title, "repo": e.repo,
                        "conclusion": e.meta.get("conclusion"), "url": e.url, "ts": e.ts}
                       for e in reversed(runs[-5:])],
        }

    @staticmethod
    def _top_contributors(events: list[GitHubEvent]) -> list[dict]:
        counts = Counter(e.actor for e in events if e.actor)
        avatars = {e.actor: e.actor_avatar for e in events if e.actor}
        return [{"actor": a, "avatar": avatars[a], "count": c} for a, c in counts.most_common(8)]

    def _releases(self, repo: Optional[str]) -> list[dict]:
        events = self.events(type="release", repo=repo, limit=6)
        return [{"repo": e.repo, "tag": e.meta.get("tag"), "name": e.title, "url": e.url, "ts": e.ts}
                for e in events]


def _resolve_db_path(path: str) -> str:
    """Usa `path` se o diretório for gravável; senão cai para data/github.db (dev local)."""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.access(os.path.dirname(path) or ".", os.W_OK):
            return path
    except OSError:
        pass
    logger.warning("GITHUB_DB_PATH %s não gravável; usando data/github.db", path)
    os.makedirs("data", exist_ok=True)
    return os.path.join("data", "github.db")


_store: Optional[GitHubStore] = None
_store_lock = threading.Lock()


def get_store() -> GitHubStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = GitHubStore(_resolve_db_path(settings.github_db_path))
        return _store
