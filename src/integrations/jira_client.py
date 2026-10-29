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
import unicodedata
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
_ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{0,9}-\d+$")
ISSUE_TYPES_TTL = 600.0
SUMMARY_MAX = 255
ANEXO_TIMEOUT = 30
_CAMPOS_OPCIONAIS = ("reporter", "labels")


@dataclass(frozen=True)
class ChamadoIssue:
    key: str
    url: str


def _normalizar(texto: str) -> str:
    """Minúsculas e sem acentos, para busca local tolerante."""
    sem = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in sem if not unicodedata.combining(c)).casefold()


def _sanitizar_labels(labels: Optional[list[str]]) -> list[str]:
    """Labels do Jira não aceitam espaços: minúsculas, `-` no lugar de espaços, só [a-z0-9-_]."""
    saida: list[str] = []
    for lb in labels or []:
        s = re.sub(r"\s+", "-", _normalizar(str(lb)).strip())
        s = re.sub(r"[^a-z0-9\-_]", "", s)[:255]
        if s and s not in saida:
            saida.append(s)
    return saida


def _sanitizar_nome_arquivo(nome: str) -> str:
    """Remove caminho, controles e caracteres perigosos; preserva a extensão."""
    base = re.split(r"[\\/]", str(nome or ""))[-1]
    base = re.sub(r"[\x00-\x1f\x7f\"<>|:*?]", "", base).strip(" .")
    if len(base) > 120:
        raiz, ponto, ext = base.rpartition(".")
        base = (raiz[: 120 - len(ext) - 1] + "." + ext) if ponto and len(ext) < 20 else base[:120]
    return base or "arquivo"


def _adf(texto: str) -> dict:
    """Converte texto em ADF (Atlassian Document Format): um parágrafo por linha."""
    paragrafos = []
    for linha in (texto or "").splitlines() or [""]:
        if linha.strip():
            paragrafos.append(
                {"type": "paragraph", "content": [{"type": "text", "text": linha}]}
            )
        else:
            paragrafos.append({"type": "paragraph", "content": []})
    return {"version": 1, "type": "doc", "content": paragrafos}


class JiraError(Exception):
    """Falha ao consultar o Jira. `reason` é curto e seguro para exibir ao usuário."""

    def __init__(self, reason: str, detail: str = "", fields: Optional[dict] = None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail  # corpo de erro do Jira, só para diagnóstico/logs
        self.fields = fields or {}  # `errors` por campo de um 400 (ex: {"reporter": "..."})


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
    id: Optional[int] = None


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
        return self._request("GET", path, metric, params=params, ok=(200,))

    def _request(
        self,
        method: str,
        path: str,
        metric: str,
        *,
        params: Optional[dict] = None,
        json: Optional[dict] = None,
        ok: tuple[int, ...] = (200, 201, 204),
        errors: Optional[dict[int, str]] = None,
        timeout: float = TIMEOUT_SECONDS,
        files: Optional[list] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> dict:
        """Requisição com timeout, métricas e mapeamento de erros para JiraError.

        GET mantém as mensagens de leitura; escrita usa as de alteração. `errors`
        permite sobrescrever a mensagem de um status específico (ex: 404 contextual).
        O corpo de erro do Jira é logado e guardado em `JiraError.detail` (nunca exibido);
        o dict `errors` do corpo 400 fica em `JiraError.fields` (para retries seletivos).
        `files` envia multipart (o requests monta o Content-Type); `headers` são extras.
        """
        escrita = method.upper() != "GET"
        start = time.perf_counter()
        error: Optional[str] = None
        try:
            kwargs: dict[str, Any] = {"timeout": timeout}
            if params is not None:
                kwargs["params"] = params
            if json is not None:
                kwargs["json"] = json
            if files is not None:
                kwargs["files"] = files
            if headers:
                kwargs["headers"] = headers
            try:
                fn = getattr(self._session, method.lower())
                resp = fn(f"{self.base_url}{path}", **kwargs)
            except requests.RequestException as e:
                logger.error("Jira: falha de rede em %s: %s", path, type(e).__name__)
                error = "Jira indisponível no momento."
                raise JiraError(error)
            status = resp.status_code
            if status not in ok:
                if status in (401, 403):
                    error = (
                        "Sem permissão para alterar o Jira."
                        if escrita
                        else "Sem permissão para consultar o Jira."
                    )
                elif status == 400 and escrita:
                    error = "Dados inválidos para o Jira."
                elif status == 404 and escrita:
                    error = "Item não encontrado no Jira."
                elif status in (400, 404):
                    error = "Projeto não encontrado no Jira."
                else:
                    error = "Jira indisponível no momento."
                if errors and status in errors:
                    error = errors[status]
                detail = ""
                campos: dict = {}
                if escrita and status == 400:
                    try:
                        corpo = resp.json()
                        detail = str(corpo)[:1000]
                        if isinstance(corpo, dict) and isinstance(corpo.get("errors"), dict):
                            campos = corpo["errors"]
                    except Exception:
                        detail = ""
                logger.error("Jira: HTTP %s em %s %s", status, method.upper(), path)
                if detail:
                    logger.error("Jira: corpo do erro 400: %s", detail)
                raise JiraError(error, detail=detail, fields=campos)
            if status == 204:
                return {}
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
            id=active.get("id"),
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

    # ---------- escrita (chamados) ----------
    @staticmethod
    def _validar_issue_key(key: str, msg: str = "Tarefa inválida.") -> str:
        if not isinstance(key, str) or not _ISSUE_KEY_RE.match(key):
            raise JiraError(msg)
        return key

    def _resolver_tipo_issue(self, project_key: str) -> str:
        """Id do tipo de issue dos chamados (configurado ou o 1º não-subtask)."""
        desejado = (settings.jira_chamados_issue_type or "").strip().casefold()
        cache_key = f"issuetypes:{project_key}"
        tipos = self._cache_get(cache_key, ISSUE_TYPES_TTL)
        if tipos is None:
            data = self._request(
                "GET",
                f"/rest/api/3/issue/createmeta/{project_key}/issuetypes",
                "jira_tipos_issue",
                ok=(200,),
            )
            brutos = data.get("issueTypes") or data.get("values") or []
            tipos = [
                (str(t.get("id")), t.get("name") or "", bool(t.get("subtask")))
                for t in brutos
                if t.get("id") is not None
            ]
            self._cache_set(cache_key, tipos)
        if desejado:
            for tid, nome, _ in tipos:
                if nome.strip().casefold() == desejado:
                    return tid
            raise JiraError("Tipo de issue dos chamados não encontrado no projeto.")
        for tid, _, subtask in tipos:
            if not subtask:
                return tid
        raise JiraError("Projeto sem tipo de issue disponível para chamados.")

    def criar_chamado(
        self,
        project_key: str,
        titulo: str,
        descricao: str,
        responsavel_account_id: str,
        solicitante_account_id: Optional[str] = None,
        solicitante_nome: Optional[str] = None,
        labels: Optional[list[str]] = None,
    ) -> ChamadoIssue:
        """Cria a issue do chamado.

        Sem prioridade (vale o padrão do projeto). Se o Jira recusar `reporter` ou
        `labels` (campos ausentes da tela em projetos team-managed), refaz UMA vez sem os
        recusados e registra as informações perdidas no topo da descrição.
        """
        key = self._validar_chave(project_key)
        if not responsavel_account_id:
            raise JiraError("Dados inválidos para o Jira.")
        resumo = " ".join((titulo or "").split())[:SUMMARY_MAX] or "Chamado"
        tipo_id = self._resolver_tipo_issue(key)
        labels_ok = _sanitizar_labels(labels)

        def _montar(removidos: frozenset) -> dict:
            perdidas: list[str] = []
            if "reporter" in removidos and solicitante_nome:
                perdidas.append(f"Solicitante: {solicitante_nome}")
            if "labels" in removidos and labels_ok:
                perdidas.append(f"Etiquetas: {', '.join(labels_ok)}")
            texto = "\n".join(perdidas + [descricao or ""]) if perdidas else (descricao or "")
            fields: dict[str, Any] = {
                "project": {"key": key},
                "issuetype": {"id": tipo_id},
                "summary": resumo,
                "description": _adf(texto),
                "assignee": {"accountId": responsavel_account_id},
            }
            if solicitante_account_id and "reporter" not in removidos:
                fields["reporter"] = {"accountId": solicitante_account_id}
            if labels_ok and "labels" not in removidos:
                fields["labels"] = labels_ok
            return {"fields": fields}

        try:
            data = self._request(
                "POST", "/rest/api/3/issue", "jira_criar_chamado",
                json=_montar(frozenset()), ok=(201,),
            )
        except JiraError as e:
            recusados = frozenset(
                c for c in _CAMPOS_OPCIONAIS if c in (e.fields or {})
            )
            if e.reason != "Dados inválidos para o Jira." or not recusados:
                raise
            logger.warning("Jira: campos recusados %s; recriando sem eles.", sorted(recusados))
            data = self._request(
                "POST", "/rest/api/3/issue", "jira_criar_chamado",
                json=_montar(recusados), ok=(201,),
            )
        novo = data.get("key")
        if not novo:
            raise JiraError("Jira indisponível no momento.")
        return ChamadoIssue(key=novo, url=f"{self.base_url}/browse/{novo}")

    def anexar(self, key: str, arquivos: list[tuple[str, bytes, str]]) -> int:
        """Anexa arquivos `(nome, conteúdo, content_type)` à issue. Retorna quantos anexou."""
        key = self._validar_issue_key(key)
        if not arquivos:
            return 0
        partes = [
            ("file", (_sanitizar_nome_arquivo(nome), conteudo,
                      tipo or "application/octet-stream"))
            for nome, conteudo, tipo in arquivos
        ]
        try:
            data = self._request(
                "POST", f"/rest/api/3/issue/{key}/attachments", "jira_anexar",
                files=partes, headers={"X-Atlassian-Token": "no-check"},
                ok=(200, 201), timeout=ANEXO_TIMEOUT,
                errors={413: "Arquivo grande demais para o Jira."},
            )
        except JiraError as e:
            if e.reason == "Arquivo grande demais para o Jira.":
                raise
            raise JiraError("Não consegui anexar os arquivos no Jira.", detail=e.detail)
        return len(data) if isinstance(data, list) else len(partes)

    def mover_para_sprint(self, sprint_id: int, issue_key: str) -> None:
        """Move a issue para a sprint (API Agile do Jira Software)."""
        key = self._validar_issue_key(issue_key)
        if not isinstance(sprint_id, int) or sprint_id <= 0:
            raise JiraError("Sprint inválida.")
        self._request(
            "POST", f"/rest/agile/1.0/sprint/{sprint_id}/issue", "jira_mover_sprint",
            json={"issues": [key]},
        )

    def transicionar(self, key: str, categoria: StatusCategory) -> None:
        """Move a issue para a 1ª transição cujo destino está na categoria pedida.
        Independe dos nomes de status (pt-BR/en). No-op se já estiver na categoria."""
        key = self._validar_issue_key(key)
        atual = self._request(
            "GET", f"/rest/api/3/issue/{key}", "jira_status_issue",
            params={"fields": "status"}, ok=(200,),
        )
        cat_atual = (((atual.get("fields") or {}).get("status") or {})
                     .get("statusCategory") or {}).get("key")
        if cat_atual == categoria:
            return
        data = self._request(
            "GET", f"/rest/api/3/issue/{key}/transitions", "jira_listar_transicoes",
            ok=(200,),
        )
        for t in data.get("transitions") or []:
            destino = ((t.get("to") or {}).get("statusCategory") or {}).get("key")
            if destino == categoria and t.get("id") is not None:
                self._request(
                    "POST", f"/rest/api/3/issue/{key}/transitions", "jira_transicionar",
                    json={"transition": {"id": str(t["id"])}}, ok=(204,),
                )
                return
        raise JiraError("Transição indisponível no Jira.")

    def comentar(self, key: str, texto: str) -> None:
        key = self._validar_issue_key(key)
        self._request(
            "POST", f"/rest/api/3/issue/{key}/comment", "jira_comentar",
            json={"body": _adf(texto)}, ok=(201,),
        )

    def registrar_worklog(
        self, key: str, inicio: datetime, segundos: int, comentario: Optional[str] = None
    ) -> str:
        """Registra uma sessão de trabalho. `inicio` deve ser aware; duração é
        arredondada ao minuto (mínimo 60s). Retorna o id do worklog."""
        key = self._validar_issue_key(key)
        if inicio.tzinfo is None or inicio.utcoffset() is None:
            raise ValueError("`inicio` precisa ser um datetime com fuso horário.")
        duracao = max(60, int(round(segundos / 60.0)) * 60)
        body: dict[str, Any] = {
            "started": inicio.strftime("%Y-%m-%dT%H:%M:%S.000%z"),
            "timeSpentSeconds": duracao,
        }
        if comentario:
            body["comment"] = _adf(comentario)
        data = self._request(
            "POST", f"/rest/api/3/issue/{key}/worklog", "jira_registrar_worklog",
            json=body, ok=(201,),
        )
        wid = data.get("id")
        if wid is None:
            raise JiraError("Jira indisponível no momento.")
        return str(wid)

    def atualizar_worklog(self, key: str, worklog_id: str, segundos: int) -> None:
        """Ajusta a duração de um worklog já registrado (arredondada ao minuto, mín. 60s)."""
        key = self._validar_issue_key(key)
        wid = str(worklog_id or "")
        if not wid.isascii() or not wid.isdigit():
            raise JiraError("Registro de horas inválido.")
        duracao = max(60, int(round(segundos / 60.0)) * 60)
        self._request(
            "PUT", f"/rest/api/3/issue/{key}/worklog/{wid}", "jira_atualizar_worklog",
            params={"adjustEstimate": "leave"},
            json={"timeSpentSeconds": duracao},
            ok=(200,),
            errors={404: "Registro de horas não encontrado no Jira."},
        )

    def buscar_usuario_por_email(self, email: str) -> Optional[tuple[str, str]]:
        """Retorna (accountId, displayName) ou None se não houver usuário."""
        email = (email or "").strip()
        if not email:
            return None
        data = self._request(
            "GET", "/rest/api/3/user/search", "jira_buscar_usuario",
            params={"query": email}, ok=(200,),
        )
        usuarios = [
            u for u in (data if isinstance(data, list) else [])
            if u.get("accountId") and u.get("accountType", "atlassian") == "atlassian"
            and u.get("active", True)
        ]
        for u in usuarios:
            if (u.get("emailAddress") or "").casefold() == email.casefold():
                return u["accountId"], u.get("displayName") or ""
        if usuarios:
            u = usuarios[0]
            return u["accountId"], u.get("displayName") or ""
        return None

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
