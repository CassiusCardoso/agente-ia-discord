"""Cliente síncrono da API REST v3 do Jira Cloud.

Conceito-Chave:
- Consulta determinística: dados factuais (sprint, backlog) NÃO passam pela LLM.
  O cliente devolve dataclasses tipadas e a interface (menu Discord) só formata.
- Fail-closed: qualquer falha vira `JiraError` com mensagem curta e segura. Nunca há
  fallback para dados mock (o bug original exibia tarefas falsas em produção).
- Anti-injeção de JQL: a chave do projeto é validada por regex antes de entrar na query.
"""

import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Optional

import requests

from src.config import settings
from src.core.metrics import metrics_collector

logger = logging.getLogger(__name__)

StatusCategory = Literal["new", "indeterminate", "done"]

TIMEOUT_SECONDS = 8
BACKLOG_LIMIT = 500
SPRINT_MAX_ISSUES = 1000
PAGE_SIZE = 100
PROJECTS_TTL = 600.0
BACKLOG_TTL = 60.0
SPRINT_FIELD = "customfield_10020"
ISSUE_FIELDS = f"summary,status,assignee,{SPRINT_FIELD}"
_PROJECT_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{0,9}$")


class JiraError(Exception):
    """Falha ao consultar o Jira. `reason` é curto e seguro para exibir ao usuário."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class JiraProject:
    key: str
    name: str


@dataclass(frozen=True)
class JiraIssue:
    key: str
    summary: str
    status_name: str
    status_category: StatusCategory
    is_blocked: bool
    assignee_first_name: Optional[str]
    url: str


@dataclass(frozen=True)
class SprintInfo:
    name: str
    start: Optional[datetime]
    end: Optional[datetime]
    issues: list[JiraIssue]


@dataclass(frozen=True)
class BacklogResult:
    issues: list[JiraIssue]
    truncated: bool


def _parse_dt(value: Any) -> Optional[datetime]:
    """Converte ISO 8601 do Jira (ex: 2026-09-01T10:00:00.000Z) em datetime aware."""
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class JiraClient:
    def __init__(self, base_url: str, email: str, api_token: str, session=None):
        self.base_url = base_url.split("/jira")[0].rstrip("/")
        self._session = session if session is not None else requests.Session()
        self._session.auth = (email, api_token)
        self._session.headers.update({"Accept": "application/json"})
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, Any]] = {}

    # ---------- infraestrutura ----------
    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def _cache_get(self, key: str, ttl: float):
        with self._lock:
            hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        return None

    def _cache_set(self, key: str, value: Any) -> None:
        with self._lock:
            self._cache[key] = (time.monotonic(), value)

    @staticmethod
    def _validar_chave(project_key: str) -> str:
        if not isinstance(project_key, str) or not _PROJECT_KEY_RE.match(project_key):
            raise JiraError("Projeto inválido.")
        return project_key

    def _get(self, path: str, params: dict, metric: str) -> dict:
        """GET com timeout, métricas e mapeamento de erros para JiraError."""
        start = time.perf_counter()
        error: Optional[str] = None
        try:
            try:
                resp = self._session.get(
                    f"{self.base_url}{path}", params=params, timeout=TIMEOUT_SECONDS
                )
            except requests.RequestException as e:
                logger.error("Jira: falha de rede em %s: %s", path, type(e).__name__)
                error = "Jira indisponível no momento."
                raise JiraError(error)
            status = resp.status_code
            if status in (401, 403):
                error = "Sem permissão para consultar o Jira."
            elif status in (400, 404):
                error = "Projeto não encontrado no Jira."
            elif status != 200:
                error = "Jira indisponível no momento."
            if error:
                logger.error("Jira: HTTP %s em %s", status, path)
                raise JiraError(error)
            try:
                return resp.json()
            except ValueError:
                error = "Jira indisponível no momento."
                logger.error("Jira: resposta não-JSON em %s", path)
                raise JiraError(error)
        finally:
            metrics_collector.record_tool_call(
                metric,
                success=error is None,
                latency_ms=(time.perf_counter() - start) * 1000,
                error=error,
            )

    def _to_issue(self, raw: dict) -> JiraIssue:
        fields = raw.get("fields") or {}
        status = fields.get("status") or {}
        status_name = status.get("name") or ""
        cat = (status.get("statusCategory") or {}).get("key")
        if cat not in ("new", "indeterminate", "done"):
            cat = "new"
        upper = status_name.upper()
        assignee = (fields.get("assignee") or {}).get("displayName")
        first = assignee.split()[0] if assignee and assignee.strip() else None
        key = raw.get("key", "")
        return JiraIssue(
            key=key,
            summary=fields.get("summary") or "",
            status_name=status_name,
            status_category=cat,
            is_blocked=("IMPEDI" in upper or "BLOCK" in upper),
            assignee_first_name=first,
            url=f"{self.base_url}/browse/{key}",
        )

    def _search(self, jql: str, max_total: int, metric: str) -> tuple[list[dict], bool]:
        """Pagina /search/jql via nextPageToken. Retorna (issues, truncado)."""
        issues: list[dict] = []
        token: Optional[str] = None
        while True:
            params = {"jql": jql, "fields": ISSUE_FIELDS, "maxResults": PAGE_SIZE}
            if token:
                params["nextPageToken"] = token
            data = self._get("/rest/api/3/search/jql", params, metric)
            issues.extend(data.get("issues") or [])
            token = data.get("nextPageToken")
            if len(issues) > max_total:
                return issues[:max_total], True
            if data.get("isLast", True) or not token:
                return issues, False

    # ---------- API pública ----------
    def listar_projetos(self) -> list[JiraProject]:
        cached = self._cache_get("projetos", PROJECTS_TTL)
        if cached is not None:
            return cached
        projetos: list[JiraProject] = []
        start_at = 0
        while True:
            data = self._get(
                "/rest/api/3/project/search",
                {"startAt": start_at, "maxResults": 50},
                "jira_listar_projetos",
            )
            values = data.get("values") or []
            for v in values:
                name = (v.get("name") or "").strip()
                if name.startswith(". "):
                    name = name[2:].strip()
                projetos.append(JiraProject(key=v.get("key", ""), name=name))
            start_at += len(values)
            if data.get("isLast", True) or not values:
                break
        projetos.sort(key=lambda p: p.name.casefold())
        self._cache_set("projetos", projetos)
        return projetos

    def sprint_ativa(self, project_key: str) -> Optional[SprintInfo]:
        key = self._validar_chave(project_key)
        raws, _ = self._search(
            f'project = "{key}" AND sprint in openSprints() ORDER BY rank',
            SPRINT_MAX_ISSUES,
            "jira_sprint_ativa",
        )
        active: Optional[dict] = None
        members: list[dict] = []
        for raw in raws:
            sprints = (raw.get("fields") or {}).get(SPRINT_FIELD) or []
            for sp in sprints:
                if sp.get("state") == "active":
                    if active is None:
                        active = sp
                    if sp.get("id") == active.get("id"):
                        members.append(raw)
                    break
        if active is None:
            return None
        return SprintInfo(
            name=active.get("name") or "Sprint ativa",
            start=_parse_dt(active.get("startDate")),
            end=_parse_dt(active.get("endDate")),
            issues=[self._to_issue(r) for r in members],
        )

    def backlog(self, project_key: str) -> BacklogResult:
        key = self._validar_chave(project_key)
        cache_key = f"backlog:{key}"
        cached = self._cache_get(cache_key, BACKLOG_TTL)
        if cached is not None:
            return cached
        raws, truncated = self._search(
            f'project = "{key}" AND sprint is EMPTY AND statusCategory != Done ORDER BY rank',
            BACKLOG_LIMIT,
            "jira_backlog",
        )
        result = BacklogResult(issues=[self._to_issue(r) for r in raws], truncated=truncated)
        self._cache_set(cache_key, result)
        return result

    def board_url(self, project_key: str) -> str:
        key = self._validar_chave(project_key)
        return f"{self.base_url}/jira/software/projects/{key}/boards"

    def project_url(self, project_key: str) -> str:
        key = self._validar_chave(project_key)
        return f"{self.base_url}/browse/{key}"


_client: Optional[JiraClient] = None
_client_lock = threading.Lock()


def get_jira_client() -> JiraClient:
    """Singleton construído a partir de `settings`."""
    global _client
    with _client_lock:
        if _client is None:
            if not (settings.jira_url and settings.jira_user_email and settings.jira_api_token):
                raise JiraError("Integração com o Jira não configurada.")
            _client = JiraClient(
                settings.jira_url, settings.jira_user_email, settings.jira_api_token
            )
        return _client
