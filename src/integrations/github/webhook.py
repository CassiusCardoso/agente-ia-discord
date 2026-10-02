"""Validação de assinatura e normalização de eventos do GitHub.

Conceito-Chave:
- O mesmo `GitHubEvent` serve para webhooks (tempo real) e para o backfill via REST
  ("events API"): o cliente converte os itens REST em payloads de webhook e reusa `normalize`.
- `normalize` é puro e determinístico; devolve None para o que não interessa ao dashboard
  (ping, eventos desconhecidos, ações irrelevantes como `synchronize`/`labeled`).
- `type` é o nome do evento de webhook (push, pull_request, issues, workflow_run...).
  Em PR fechado com merge, `action` vira "merged".
"""

import hashlib
import hmac
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Optional


@dataclass(frozen=True)
class GitHubEvent:
    id: Optional[int]  # definido pelo store ao inserir
    delivery_id: Optional[str]
    type: str
    action: Optional[str]
    repo: Optional[str]
    actor: Optional[str]
    actor_avatar: Optional[str]
    title: Optional[str]
    url: Optional[str]
    ts: str  # ISO UTC, ex.: 2026-10-02T12:00:00Z
    meta: dict = field(default_factory=dict)

    def with_id(self, new_id: int) -> "GitHubEvent":
        return replace(self, id=new_id)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("delivery_id", None)
        return d


def verify_signature(body: bytes, header: Optional[str], secret: Optional[str]) -> bool:
    if not secret or not header:
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header.strip(), expected)


# --------------------------------------------------------------------------
# Utilitários
# --------------------------------------------------------------------------
def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: Any) -> Optional[datetime]:
    """ISO 8601 (com Z ou offset) ou epoch -> datetime UTC aware."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, timezone.utc)
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, OverflowError, OSError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_iso(value: Any) -> Optional[str]:
    dt = parse_ts(value)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def _first_line(text: Any, limit: int = 200) -> Optional[str]:
    if not isinstance(text, str) or not text.strip():
        return None
    return text.strip().splitlines()[0][:limit]


def _g(d: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(d, dict):
            return None
        d = d.get(key)
    return d


def _duration_s(start: Any, end: Any) -> Optional[float]:
    a, b = parse_ts(start), parse_ts(end)
    if not a or not b:
        return None
    return max((b - a).total_seconds(), 0.0)


# --------------------------------------------------------------------------
# normalize
# --------------------------------------------------------------------------
def normalize(
    event_type: str,
    payload: dict,
    delivery_id: Optional[str] = None,
    owner_type: Optional[str] = None,
    ts: Optional[str] = None,
) -> Optional[GitHubEvent]:
    """Converte um evento de webhook em `GitHubEvent` (None se irrelevante).

    `ts` força o timestamp (backfill REST); sem ele usa as datas do payload.
    """
    if owner_type is None:
        from src.config import settings
        owner_type = settings.github_owner_type
    handler = _HANDLERS.get(event_type)
    if handler is None:
        return None
    parsed = handler(payload, owner_type)
    if parsed is None:
        return None
    type_, action, title, url, meta, event_ts = parsed
    sender = payload.get("sender") or {}
    return GitHubEvent(
        id=None,
        delivery_id=delivery_id,
        type=type_,
        action=action,
        repo=_g(payload, "repository", "name"),
        actor=sender.get("login"),
        actor_avatar=sender.get("avatar_url"),
        title=title,
        url=url,
        ts=to_iso(ts) or to_iso(event_ts) or _now_iso(),
        meta=meta,
    )


def _repo_url(p: dict) -> Optional[str]:
    return _g(p, "repository", "html_url")


def _push(p: dict, owner_type: str):
    if p.get("deleted"):
        return None
    commits = p.get("commits") or []
    count = p.get("size") if isinstance(p.get("size"), int) else len(commits)
    head_sha = p.get("after") or p.get("head") or _g(p, "head_commit", "id") or ""
    ref = p.get("ref") or ""
    branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
    message = _first_line(_g(p, "head_commit", "message")) or (
        _first_line(commits[-1].get("message")) if commits and isinstance(commits[-1], dict) else None
    )
    url = _g(p, "head_commit", "url") or p.get("compare")
    meta = {"commits": count, "branch": branch, "head": head_sha[:7]}
    if p.get("forced"):
        meta["forced"] = True
    return "push", "pushed", message or f"{count} commit(s) em {branch}", url, meta, _g(p, "head_commit", "timestamp")


def _create(p: dict, owner_type: str):
    ref = p.get("ref")
    meta = {"ref": ref, "ref_type": p.get("ref_type")}
    return "create", "created", ref or _g(p, "repository", "name"), _repo_url(p), meta, None


def _delete(p: dict, owner_type: str):
    ref = p.get("ref")
    meta = {"ref": ref, "ref_type": p.get("ref_type")}
    return "delete", "deleted", ref or _g(p, "repository", "name"), _repo_url(p), meta, None


def _pull_request(p: dict, owner_type: str):
    pr = p.get("pull_request") or {}
    action = p.get("action")
    if action == "closed":
        action = "merged" if pr.get("merged") or pr.get("merged_at") else "closed"
    if action not in ("opened", "closed", "merged", "reopened", "ready_for_review"):
        return None
    meta = {
        "number": pr.get("number") or p.get("number"),
        "additions": pr.get("additions"),
        "deletions": pr.get("deletions"),
        "created_at": to_iso(pr.get("created_at")),
        "merged_at": to_iso(pr.get("merged_at")),
    }
    event_ts = {
        "merged": pr.get("merged_at"),
        "closed": pr.get("closed_at"),
        "opened": pr.get("created_at"),
    }.get(action) or pr.get("updated_at")
    return "pull_request", action, pr.get("title"), pr.get("html_url"), meta, event_ts


def _pull_request_review(p: dict, owner_type: str):
    if p.get("action") not in ("submitted", "created"):
        return None
    pr = p.get("pull_request") or {}
    review = p.get("review") or {}
    meta = {"number": pr.get("number"), "state": (review.get("state") or "").lower()}
    return ("pull_request_review", "submitted", pr.get("title"),
            review.get("html_url") or pr.get("html_url"), meta, review.get("submitted_at"))


def _issues(p: dict, owner_type: str):
    action = p.get("action")
    if action not in ("opened", "closed", "reopened"):
        return None
    issue = p.get("issue") or {}
    meta = {"number": issue.get("number")}
    event_ts = issue.get("closed_at") if action == "closed" else issue.get("created_at")
    return "issues", action, issue.get("title"), issue.get("html_url"), meta, event_ts or issue.get("updated_at")


def _issue_comment(p: dict, owner_type: str):
    if p.get("action") != "created":
        return None
    issue = p.get("issue") or {}
    comment = p.get("comment") or {}
    meta = {"number": issue.get("number"), "is_pr": "pull_request" in issue}
    return ("issue_comment", "created", issue.get("title"),
            comment.get("html_url") or issue.get("html_url"), meta, comment.get("created_at"))


def _release(p: dict, owner_type: str):
    if p.get("action") not in ("published", "released"):
        return None
    rel = p.get("release") or {}
    title = rel.get("name") or rel.get("tag_name")
    return "release", "published", title, rel.get("html_url"), {"tag": rel.get("tag_name")}, rel.get("published_at")


def _workflow_run(p: dict, owner_type: str):
    if p.get("action") != "completed":
        return None
    run = p.get("workflow_run") or {}
    name = run.get("name") or _g(p, "workflow", "name")
    meta = {
        "name": name,
        "conclusion": run.get("conclusion"),
        "duration_s": _duration_s(run.get("run_started_at"), run.get("updated_at")),
        "branch": run.get("head_branch"),
    }
    return "workflow_run", "completed", name, run.get("html_url"), meta, run.get("updated_at")


def _repository(p: dict, owner_type: str):
    action = p.get("action")
    if action not in ("created", "deleted", "archived", "unarchived", "publicized", "privatized",
                      "renamed", "transferred"):
        return None
    repo = p.get("repository") or {}
    return "repository", action, repo.get("full_name") or repo.get("name"), repo.get("html_url"), {}, repo.get("updated_at")


def _member(p: dict, owner_type: str):
    if owner_type == "user":
        return None
    member = p.get("member") or {}
    return "member", p.get("action"), member.get("login"), member.get("html_url"), {}, None


def _organization(p: dict, owner_type: str):
    if owner_type == "user":
        return None
    user = _g(p, "membership", "user") or {}
    return "organization", p.get("action"), user.get("login"), user.get("html_url"), {}, None


def _fork(p: dict, owner_type: str):
    forkee = p.get("forkee") or {}
    return "fork", "created", forkee.get("full_name"), forkee.get("html_url"), {}, forkee.get("created_at")


def _star(p: dict, owner_type: str):
    action = p.get("action")
    if action not in ("created", "deleted"):
        return None
    repo = p.get("repository") or {}
    meta = {"stars": repo.get("stargazers_count")}
    return "star", action, repo.get("full_name") or repo.get("name"), repo.get("html_url"), meta, p.get("starred_at")


# `watch` é ignorado de propósito: o GitHub o envia junto com `star` (duplicaria o evento).
_HANDLERS = {
    "push": _push,
    "create": _create,
    "delete": _delete,
    "pull_request": _pull_request,
    "pull_request_review": _pull_request_review,
    "issues": _issues,
    "issue_comment": _issue_comment,
    "release": _release,
    "workflow_run": _workflow_run,
    "repository": _repository,
    "member": _member,
    "organization": _organization,
    "fork": _fork,
    "star": _star,
}
