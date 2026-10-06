"""Cliente síncrono da API REST do GitHub (backfill de eventos e listagem de repositórios).

Mesmo padrão do `jira_client`: falhas viram `GitHubError` com mensagem curta e segura.
O backfill converte os itens da "events API" em payloads de webhook e reusa `normalize`.
"""

import logging
import threading
import time
from typing import Optional

import requests

from src.config import settings
from src.core.metrics import metrics_collector
from src.integrations.github.store import get_store
from src.integrations.github.webhook import GitHubEvent, normalize

logger = logging.getLogger(__name__)

API_URL = "https://api.github.com"
TIMEOUT_SECONDS = 10
PER_PAGE = 100

# tipo da events API -> nome do evento de webhook
REST_EVENT_TYPES = {
    "PushEvent": "push",
    "CreateEvent": "create",
    "DeleteEvent": "delete",
    "PullRequestEvent": "pull_request",
    "PullRequestReviewEvent": "pull_request_review",
    "IssuesEvent": "issues",
    "IssueCommentEvent": "issue_comment",
    "ReleaseEvent": "release",
    "ForkEvent": "fork",
    "WatchEvent": "star",
    "MemberEvent": "member",
}

MEMBERS_TTL = 3600

UNAVAILABLE = "GitHub indisponível no momento."


class GitHubError(Exception):
    """Falha ao consultar o GitHub. `reason` é curto e seguro para exibir ao usuário."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class GitHubClient:
    def __init__(self, owner: str, owner_type: str, token: str, session=None):
        self.owner = owner
        self.owner_type = owner_type
        self._session = session if session is not None else requests.Session()
        self._members_cache: Optional[tuple[float, list[str]]] = None
        self._session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })

    def _get(self, path: str, params: Optional[dict] = None, metric: str = "github_api"):
        start = time.perf_counter()
        error: Optional[str] = None
        try:
            try:
                resp = self._session.get(f"{API_URL}{path}", params=params, timeout=TIMEOUT_SECONDS)
            except requests.RequestException:
                logger.exception("GitHub: falha de rede em %s", path)
                error = UNAVAILABLE
                raise GitHubError(error)
            if resp.status_code in (401, 403):
                error = "Sem permissão para consultar o GitHub."
            elif resp.status_code == 404:
                error = "Recurso não encontrado no GitHub."
            elif resp.status_code != 200:
                error = UNAVAILABLE
            if error:
                logger.error("GitHub: HTTP %s em %s", resp.status_code, path)
                raise GitHubError(error)
            try:
                return resp.json()
            except ValueError:
                error = UNAVAILABLE
                raise GitHubError(error)
        finally:
            metrics_collector.record_tool_call(
                metric, success=error is None,
                latency_ms=(time.perf_counter() - start) * 1000, error=error,
            )

    def list_owner_repos(self) -> list[dict]:
        """Repositórios do próprio usuário (token autenticado), paginado."""
        repos: list[dict] = []
        page = 1
        while True:
            batch = self._get("/user/repos", {"affiliation": "owner", "per_page": PER_PAGE, "page": page},
                              "github_list_repos")
            repos.extend(batch)
            if len(batch) < PER_PAGE:
                return repos
            page += 1

    def list_org_members(self) -> list[str]:
        """Logins dos membros da org (cache de 1h). Falhas viram lista vazia."""
        if self.owner_type != "org":
            return []
        cached = self._members_cache
        if cached and time.monotonic() - cached[0] < MEMBERS_TTL:
            return cached[1]
        try:
            members = self._get(f"/orgs/{self.owner}/members", {"per_page": PER_PAGE}, "github_org_members")
        except GitHubError:
            return []
        logins = [m["login"] for m in members if m.get("login")]
        self._members_cache = (time.monotonic(), logins)
        return logins

    def backfill_events(self, limit: int = 300) -> list[GitHubEvent]:
        """Eventos recentes do owner, do mais antigo ao mais novo."""
        if self.owner_type == "org":
            me = self._get("/user")["login"]
            path = f"/users/{me}/events/orgs/{self.owner}"
        else:
            path = f"/users/{self.owner}/events"

        items: list[dict] = []
        for page in range(1, -(-limit // PER_PAGE) + 1):
            batch = self._get(path, {"per_page": PER_PAGE, "page": page}, "github_backfill")
            items.extend(batch)
            if len(batch) < PER_PAGE:
                break

        events = [ev for ev in (self._to_event(item) for item in items[:limit]) if ev]
        return events[::-1]

    def _to_event(self, item: dict) -> Optional[GitHubEvent]:
        event_type = REST_EVENT_TYPES.get(item.get("type"))
        if not event_type:
            return None
        full_name = (item.get("repo") or {}).get("name", "")
        payload = dict(item.get("payload") or {})
        payload["repository"] = {
            "name": full_name.split("/")[-1],
            "full_name": full_name,
            "html_url": f"https://github.com/{full_name}",
        }
        payload["sender"] = item.get("actor") or {}
        if event_type == "star":
            payload["action"] = "created"
        return normalize(event_type, payload, delivery_id=f"api:{item.get('id')}",
                         owner_type=self.owner_type, ts=item.get("created_at"))


_client: Optional[GitHubClient] = None
_client_lock = threading.Lock()


def get_github_client() -> GitHubClient:
    """Singleton construído a partir de `settings`."""
    global _client
    with _client_lock:
        if _client is None:
            if not (settings.github_owner and settings.github_token):
                raise GitHubError("Integração com o GitHub não configurada.")
            _client = GitHubClient(settings.github_owner, settings.github_owner_type, settings.github_token)
        return _client


def run_backfill() -> int:
    """Busca os eventos recentes e grava os que ainda não existem. Devolve quantos entraram."""
    store = get_store()
    return sum(1 for ev in get_github_client().backfill_events() if store.insert(ev))
