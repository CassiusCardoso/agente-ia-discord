"""Menu interativo do Jira no Discord (Lia / ACME Consultoria).

A consulta de sprint e backlog é 100% via menu — a LLM não participa.

Organização:
- Funções PURAS de formatação e de custom_id (testáveis sem Discord).
- Componentes persistentes (``discord.ui.DynamicItem``): o estado vive no
  ``custom_id`` (ex.: ``jira:backlog:HOR:2:10``), logo os botões continuam
  funcionando após reiniciar o bot.
- Fluxos assíncronos (``open_menu``, ``show_sprint``, ``show_backlog``...) que
  chamam o ``JiraClient`` (síncrono) via ``asyncio.to_thread``.

Navegação: menu de projetos -> sprint <-> backlog -> projetos.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Iterable, Optional

import discord

from src.bot.ui_components import create_acme_embed

try:
    from src.integrations.jira_client import JiraError, get_jira_client
except ModuleNotFoundError as _exc:  # módulo do Agente 1 ainda ausente
    if _exc.name not in ("src.integrations", "src.integrations.jira_client"):
        raise

    class JiraError(Exception):  # type: ignore[no-redef]
        """Fallback até existir src/integrations/jira_client.py."""

        def __init__(self, reason: str = "Jira indisponível."):
            super().__init__(reason)
            self.reason = reason

    def get_jira_client():  # type: ignore[no-redef]
        raise JiraError("Integração com o Jira não disponível.")


logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# Constantes
# --------------------------------------------------------------------------
EMBED_DESC_LIMIT = 4096
SELECT_MAX_OPTIONS = 25  # limite do Discord por Select
MAX_SELECTS = 5  # 5 linhas de componentes por mensagem
PAGE_SIZE = 10
SPRINT_MAX_LINES = 10
TITLE_MAX = 50
TAIL_RESERVE = 260  # espaço reservado p/ rodapé ("Mostrando...", "+N ver todas")
GENERIC_ERROR = "Não consegui consultar o Jira agora. Tente novamente em instantes."
INVALID_ID_ERROR = "Ação inválida. Use /jira para abrir o menu novamente."

KEY_PATTERN = r"[A-Z][A-Z0-9]{0,9}"
KEY_RE = re.compile(rf"^{KEY_PATTERN}$")
_NUM = r"[0-9]{1,4}"

PROJETOS_ID = "jira:projetos"
SELECT_TEMPLATE = rf"jira:select:(?P<n>[0-9])"
SPRINT_TEMPLATE = rf"jira:sprint:(?P<key>{KEY_PATTERN})"
BACKLOG_TEMPLATE = rf"jira:backlog:(?P<key>{KEY_PATTERN}):(?P<page>{_NUM}):(?P<size>10|all)"

_CATEGORY_EMOJI = {"blocked": "🔴", "indeterminate": "🟡", "new": "🔵", "done": "✅"}
_ORDER = {"blocked": 0, "indeterminate": 1, "new": 2, "done": 3}


# --------------------------------------------------------------------------
# custom_id: build / parse
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class ParsedId:
    """Resultado do parse de um custom_id do menu Jira."""

    action: str  # projetos | select | sprint | backlog
    key: Optional[str] = None
    page: int = 0
    size: str = "10"
    index: int = 0


def valid_key(key: object) -> bool:
    """True se `key` é uma chave de projeto Jira válida."""
    return isinstance(key, str) and KEY_RE.match(key) is not None


def build_sprint_id(key: str) -> str:
    if not valid_key(key):
        raise ValueError(f"Chave de projeto inválida: {key!r}")
    return f"jira:sprint:{key}"


def build_backlog_id(key: str, page: int = 0, size: str = "10") -> str:
    if not valid_key(key):
        raise ValueError(f"Chave de projeto inválida: {key!r}")
    if size not in ("10", "all") or not (0 <= page <= 9999):
        raise ValueError("Parâmetros de backlog inválidos")
    return f"jira:backlog:{key}:{page}:{size}"


def build_select_id(index: int) -> str:
    if not (0 <= index < MAX_SELECTS):
        raise ValueError("Índice de select inválido")
    return f"jira:select:{index}"


def parse_custom_id(custom_id: str) -> Optional[ParsedId]:
    """Interpreta e valida um custom_id; devolve None se inválido."""
    if not isinstance(custom_id, str) or len(custom_id) > 100:
        return None
    if custom_id == PROJETOS_ID:
        return ParsedId("projetos")
    m = re.fullmatch(SELECT_TEMPLATE, custom_id)
    if m:
        idx = int(m["n"])
        return ParsedId("select", index=idx) if idx < MAX_SELECTS else None
    m = re.fullmatch(SPRINT_TEMPLATE, custom_id)
    if m:
        return ParsedId("sprint", key=m["key"])
    m = re.fullmatch(BACKLOG_TEMPLATE, custom_id)
    if m:
        return ParsedId("backlog", key=m["key"], page=int(m["page"]), size=m["size"])
    return None


# --------------------------------------------------------------------------
# Formatação (pura)
# --------------------------------------------------------------------------
def _escape(text: str) -> str:
    """Escapa markdown/menções para texto vindo do Jira."""
    return re.sub(r"([\\*_`~|\[\]<>@])", r"\\\1", text)


def truncate_title(title: str, limit: int = TITLE_MAX) -> str:
    """Corta o título em `limit` caracteres, terminando com '…'."""
    title = " ".join((title or "").split())
    if len(title) <= limit:
        return title
    return title[: limit - 1].rstrip() + "…"


def issue_bucket(issue: Any) -> str:
    """Classifica: blocked | new | indeterminate | done (impedimento tem prioridade, exceto concluído)."""
    if getattr(issue, "status_category", "new") == "done":
        return "done"
    if getattr(issue, "is_blocked", False):
        return "blocked"
    cat = getattr(issue, "status_category", "new")
    return cat if cat in ("new", "indeterminate") else "new"


def format_issue_line(issue: Any) -> str:
    """Uma linha por issue: ``🔴 [HOR-186](url)  Título — Joyce``."""
    emoji = _CATEGORY_EMOJI[issue_bucket(issue)]
    who = issue.assignee_first_name or "sem responsável"
    title = _escape(truncate_title(issue.summary))
    return f"{emoji} [{issue.key}]({issue.url})  {title} — {_escape(who)}"


def sort_issues(issues: Iterable[Any]) -> list:
    """Ordena impedimento -> em andamento -> pendente -> concluído (estável)."""
    return sorted(issues, key=lambda i: _ORDER[issue_bucket(i)])


def _plural(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def sprint_counts(issues: Iterable[Any]) -> dict:
    counts = {"new": 0, "indeterminate": 0, "blocked": 0, "done": 0}
    for i in issues:
        counts[issue_bucket(i)] += 1
    return counts


def sprint_date_line(sprint: Any, today: date) -> str:
    """``28/09 → 29/09 · ⚠️ atrasada 2 dias`` (partes ausentes são omitidas)."""
    start, end = sprint.start, sprint.end
    parts = []
    if start and end:
        parts.append(f"{start:%d/%m} → {end:%d/%m}")
    elif end:
        parts.append(f"até {end:%d/%m}")
    elif start:
        parts.append(f"desde {start:%d/%m}")
    if end is not None:
        end_day = end.date() if isinstance(end, datetime) else end
        late = (today - end_day).days
        if late > 0:
            parts.append(f"⚠️ atrasada {_plural(late, 'dia', 'dias')}")
    return " · ".join(parts)


@dataclass(frozen=True)
class SprintView:
    title: str
    description: str


def format_sprint(
    project_name: str,
    sprint: Any,
    board_url: str,
    today: Optional[date] = None,
    max_lines: int = SPRINT_MAX_LINES,
) -> SprintView:
    """Monta título e descrição do painel da sprint."""
    today = today or date.today()
    c = sprint_counts(sprint.issues)
    summary = " · ".join(
        [
            f"🔵 {_plural(c['new'], 'pendente', 'pendentes')}",
            f"🟡 {c['indeterminate']} em andamento",
            f"🔴 {_plural(c['blocked'], 'impedimento', 'impedimentos')}",
            f"✅ {_plural(c['done'], 'concluído', 'concluídos')}",
        ]
    )
    header = [x for x in (sprint_date_line(sprint, today), summary) if x]
    ordered = sort_issues(sprint.issues)
    lines = [format_issue_line(i) for i in ordered[:max_lines]]
    extra = len(ordered) - len(lines)
    if extra > 0:
        lines.append(f"[+{extra} no Jira]({board_url})")
    body = "\n".join(header)
    if lines:
        body += "\n\n" + "\n".join(lines)
    return SprintView(title=f"{project_name} · Sprint {sprint.name}", description=body[:EMBED_DESC_LIMIT])


def no_sprint_message(project_name: str) -> str:
    return f"Nenhuma sprint ativa em {project_name}."


@dataclass(frozen=True)
class BacklogPage:
    title: str
    description: str
    page: int  # página efetiva (após clamp)
    pages: int  # total de páginas (1 no modo "all")
    shown: int  # quantidade de issues exibidas


def count_label(n: int, truncated: bool) -> str:
    return f">{n}" if truncated else str(n)


def format_backlog_page(
    project_name: str,
    issues: list,
    truncated: bool,
    project_url: str,
    page: int = 0,
    size: str = "10",
) -> BacklogPage:
    """Monta uma página do backlog (`size` = '10' ou 'all')."""
    total = len(issues)
    label = count_label(total, truncated)
    noun = "tarefa" if total == 1 and not truncated else "tarefas"
    title = f"{project_name} · Backlog — {label} {noun}"
    if total == 0:
        return BacklogPage(title, "Backlog vazio.", 0, 1, 0)

    if size == "all":
        lines: list[str] = []
        used = 0
        budget = EMBED_DESC_LIMIT - TAIL_RESERVE
        for issue in issues:
            line = format_issue_line(issue)
            cost = len(line) + 1
            if used + cost > budget:
                break
            lines.append(line)
            used += cost
        shown = len(lines)
        tail = f"Mostrando 1–{shown} de {label}"
        if shown < total or truncated:
            rest = total - shown
            more = f"+{rest} — " if rest > 0 else ""
            tail += f"\n[{more}ver todas no Jira]({project_url})"
        return BacklogPage(title, "\n".join(lines) + "\n\n" + tail, 0, 1, shown)

    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    start = page * PAGE_SIZE
    chunk = issues[start : start + PAGE_SIZE]
    tail = f"Mostrando {start + 1}–{start + len(chunk)} de {label}"
    if truncated and page == pages - 1:
        tail += f"\n[ver todas no Jira]({project_url})"
    desc = "\n".join(format_issue_line(i) for i in chunk) + "\n\n" + tail
    return BacklogPage(title, desc[:EMBED_DESC_LIMIT], page, pages, len(chunk))


def chunk_projects(projects: list, size: int = SELECT_MAX_OPTIONS, max_chunks: int = MAX_SELECTS):
    """Ordena por nome e divide em blocos de ≤25. Retorna (blocos, qtd_omitida)."""
    ordered = sorted(projects, key=lambda p: p.name.casefold())
    chunks = [ordered[i : i + size] for i in range(0, len(ordered), size)]
    omitted = sum(len(c) for c in chunks[max_chunks:])
    return chunks[:max_chunks], omitted


# --------------------------------------------------------------------------
# Componentes
# --------------------------------------------------------------------------
class ProjetoSelect(discord.ui.DynamicItem[discord.ui.Select], template=SELECT_TEMPLATE):
    """Select persistente de projetos; `n` identifica o bloco de até 25."""

    def __init__(self, index: int, projects: Optional[list] = None, placeholder: str = "Escolha um projeto"):
        options = [
            discord.SelectOption(label=p.name[:100] or p.key, value=p.key, description=p.key)
            for p in (projects or [])
        ] or [discord.SelectOption(label="—", value="-")]
        super().__init__(
            discord.ui.Select(
                custom_id=build_select_id(index),
                placeholder=placeholder,
                options=options,
                row=index,
            )
        )
        self.index = index

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(int(match["n"]))

    async def callback(self, interaction: discord.Interaction):
        values = (interaction.data or {}).get("values") or []
        key = values[0] if values else None
        if not valid_key(key):
            await _reply_invalid(interaction)
            return
        await show_sprint(interaction, key)


class SprintButton(discord.ui.DynamicItem[discord.ui.Button], template=SPRINT_TEMPLATE):
    def __init__(self, key: str, *, label: str = "📊 Sprint", style=discord.ButtonStyle.primary, row: Optional[int] = None):
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=build_sprint_id(key), row=row))
        self.key = key

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["key"])

    async def callback(self, interaction: discord.Interaction):
        await show_sprint(interaction, self.key)


class BacklogButton(discord.ui.DynamicItem[discord.ui.Button], template=BACKLOG_TEMPLATE):
    """Abre/navega o backlog: `page` e `size` ficam no custom_id."""

    def __init__(
        self,
        key: str,
        page: int = 0,
        size: str = "10",
        *,
        label: str = "📥 Backlog",
        style=discord.ButtonStyle.secondary,
        disabled: bool = False,
        row: Optional[int] = None,
    ):
        super().__init__(
            discord.ui.Button(
                label=label, style=style, disabled=disabled, row=row,
                custom_id=build_backlog_id(key, page, size),
            )
        )
        self.key, self.page, self.size = key, page, size

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["key"], int(match["page"]), match["size"])

    async def callback(self, interaction: discord.Interaction):
        await show_backlog(interaction, self.key, self.page, self.size)


class ProjetosButton(discord.ui.DynamicItem[discord.ui.Button], template=re.escape(PROJETOS_ID)):
    def __init__(self, *, row: Optional[int] = None):
        super().__init__(
            discord.ui.Button(label="↩ Projetos", style=discord.ButtonStyle.secondary, custom_id=PROJETOS_ID, row=row)
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        await show_projects(interaction, new_message=False)


DYNAMIC_ITEMS = (ProjetoSelect, SprintButton, BacklogButton, ProjetosButton)


def register_jira_components(client: discord.Client) -> None:
    """Registra os DynamicItems persistentes (chamar no setup_hook)."""
    client.add_dynamic_items(*DYNAMIC_ITEMS)


# --------------------------------------------------------------------------
# Builders de View
# --------------------------------------------------------------------------
def build_projects_view(projects: list) -> tuple[discord.ui.View, int]:
    """View com 1..5 selects. Retorna (view, projetos_omitidos)."""
    chunks, omitted = chunk_projects(projects)
    view = discord.ui.View(timeout=None)
    for i, chunk in enumerate(chunks):
        if len(chunks) == 1:
            ph = "Escolha um projeto"
        else:
            ph = f"Projetos {chunk[0].name[:1].upper()}–{chunk[-1].name[:1].upper()}"
        view.add_item(ProjetoSelect(i, chunk, ph))
    return view, omitted


def build_sprint_view(key: str, board_url: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(SprintButton(key, style=discord.ButtonStyle.primary))
    view.add_item(BacklogButton(key))
    view.add_item(discord.ui.Button(label="🔗 Abrir no Jira", style=discord.ButtonStyle.link, url=board_url))
    view.add_item(ProjetosButton())
    return view


def build_backlog_view(key: str, page: BacklogPage, size: str, project_url: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    if size == "10":
        view.add_item(BacklogButton(key, max(page.page - 1, 0), "10", label="◀", disabled=page.page <= 0, row=0))
        view.add_item(BacklogButton(key, min(page.page + 1, 9999), "10", label="▶", disabled=page.page >= page.pages - 1, row=0))
        view.add_item(BacklogButton(key, 0, "all", label="Todas", row=0))
    else:
        view.add_item(BacklogButton(key, 0, "10", label="10 por página", row=0))
    view.add_item(SprintButton(key, label="📊 Sprint", style=discord.ButtonStyle.secondary, row=1))
    view.add_item(discord.ui.Button(label="🔗 Abrir no Jira", style=discord.ButtonStyle.link, url=project_url, row=1))
    view.add_item(ProjetosButton(row=1))
    return view


def build_error_view() -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(ProjetosButton())
    return view


def _compact_embed(title: str, description: str, color: Optional[int] = None) -> discord.Embed:
    kwargs = {"color": color} if color is not None else {}
    return create_acme_embed(title=title, description=description, source="Atlassian Jira", compact=True, **kwargs)


# --------------------------------------------------------------------------
# Fluxos assíncronos
# --------------------------------------------------------------------------
async def _call(method: str, *args):
    """Chama o JiraClient (síncrono) fora do event loop."""
    client = get_jira_client()
    return await asyncio.to_thread(getattr(client, method), *args)


async def _project_name(key: str) -> str:
    try:
        for p in await _call("listar_projetos"):
            if p.key == key:
                return p.name
    except JiraError:
        pass
    return key


async def _reply_invalid(interaction: discord.Interaction) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(INVALID_ID_ERROR, ephemeral=True)
        else:
            await interaction.response.send_message(INVALID_ID_ERROR, ephemeral=True)
    except discord.HTTPException:
        logger.exception("Falha ao responder ação inválida do menu Jira")


async def _finish(interaction: discord.Interaction, embed: discord.Embed, view: discord.ui.View, new_message: bool) -> None:
    """Entrega o resultado: nova mensagem pública (entrada) ou edição da atual (navegação)."""
    try:
        if new_message:
            await interaction.followup.send(embed=embed, view=view)
        else:
            await interaction.edit_original_response(embed=embed, view=view)
    except discord.HTTPException:
        logger.exception("Falha ao enviar/editar mensagem do menu Jira")


def _error_embed(reason: str) -> discord.Embed:
    return _compact_embed("Jira", reason, color=0xDC2626)


async def _guarded(interaction: discord.Interaction, new_message: bool, builder) -> None:
    """Defer + executa `builder()` (retorna embed, view) tratando erros."""
    if not interaction.response.is_done():
        await interaction.response.defer()
    try:
        embed, view = await builder()
    except JiraError as exc:
        embed, view = _error_embed(exc.reason), build_error_view()
    except Exception:
        logger.exception("Erro inesperado no menu Jira")
        embed, view = _error_embed(GENERIC_ERROR), build_error_view()
    await _finish(interaction, embed, view, new_message)


async def show_projects(interaction: discord.Interaction, *, new_message: bool = False) -> None:
    async def build():
        projects = await _call("listar_projetos")
        if not projects:
            return _compact_embed("Jira", "Nenhum projeto disponível no Jira."), build_error_view()
        view, omitted = build_projects_view(projects)
        desc = "Escolha um projeto para ver a sprint ativa."
        if omitted:
            desc += f"\n⚠️ {omitted} projeto(s) não listados (limite do Discord)."
        return _compact_embed("Jira · Projetos", desc), view

    await _guarded(interaction, new_message, build)


async def open_menu(interaction: discord.Interaction) -> None:
    """Ponto de entrada (botão da ACMEView e /jira): menu público em nova mensagem."""
    await show_projects(interaction, new_message=True)


async def show_sprint(interaction: discord.Interaction, key: str) -> None:
    async def build():
        sprint = await _call("sprint_ativa", key)
        name = await _project_name(key)
        board = await _call("board_url", key)
        view = build_sprint_view(key, board)
        if sprint is None:
            return _compact_embed(f"{name} · Sprint", no_sprint_message(name)), view
        sv = format_sprint(name, sprint, board)
        return _compact_embed(sv.title, sv.description), view

    await _guarded(interaction, False, build)


async def show_backlog(interaction: discord.Interaction, key: str, page: int = 0, size: str = "10") -> None:
    async def build():
        result = await _call("backlog", key)
        name = await _project_name(key)
        url = await _call("project_url", key)
        bp = format_backlog_page(name, result.issues, result.truncated, url, page, size)
        return _compact_embed(bp.title, bp.description), build_backlog_view(key, bp, size, url)

    await _guarded(interaction, False, build)


# --------------------------------------------------------------------------
# Slash command
# --------------------------------------------------------------------------
async def jira_command(interaction: discord.Interaction) -> None:
    """/jira — abre o menu de projetos (resposta pública)."""
    await open_menu(interaction)


def register_jira_command(tree: discord.app_commands.CommandTree) -> None:
    tree.add_command(
        discord.app_commands.Command(
            name="jira",
            description="Consulta a sprint e o backlog dos projetos do Jira",
            callback=jira_command,
        )
    )
