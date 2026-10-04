"""Tool /github no Discord: resumo das últimas 24h + link assinado para o dashboard ao vivo.

A resposta é efêmera: só quem abriu a tool recebe o link (que carrega um token com expiração).
"""

import asyncio
import logging

import discord

from src.bot.ui_components import create_acme_embed
from src.config import settings
from src.core import dashboard_auth
from src.integrations.github.store import get_store

logger = logging.getLogger(__name__)

ERROR_COLOR = 0xDC2626


def _embed(title: str, description: str, color: int = None) -> discord.Embed:
    kwargs = {"color": color} if color is not None else {}
    return create_acme_embed(title=title, description=description, source="GitHub", compact=True, **kwargs)


def _missing_config() -> list[str]:
    missing = []
    if not settings.github_owner:
        missing.append("GITHUB_OWNER")
    if not settings.dashboard_signing_key:
        missing.append("DASHBOARD_SIGNING_KEY")
    if not settings.resolved_public_base_url():
        missing.append("PUBLIC_BASE_URL (ou RAILWAY_PUBLIC_DOMAIN)")
    return missing


def format_summary(summary: dict) -> str:
    kpis = summary["kpis"]
    rate = kpis["ci_success_rate"]["value"]
    if rate is None:
        ci = "sem execuções"
    else:
        ci = f"{'✅' if rate >= 80 else '❌'} {rate:.0f}%"
    releases = summary["releases"]
    release = (releases[0]["tag"] or releases[0]["name"]) if releases else "nenhum"
    return "\n".join([
        f"📦 **{kpis['commits']['value']}** commits",
        f"🔀 **{kpis['prs_opened']['value']}** PRs abertos · **{kpis['prs_merged']['value']}** merged",
        f"🐛 **{kpis['issues_opened']['value']}** issues abertas · **{kpis['issues_closed']['value']}** fechadas",
        f"⚙️ CI: {ci}",
        f"🏷️ Último release: {release}",
    ])


async def open_github(interaction: discord.Interaction) -> None:
    """Entrada da tool (botão da ACMEView e /github)."""
    missing = _missing_config()
    if missing:
        embed = _embed("GitHub", "Configuração ausente: defina " + ", ".join(missing) + ".", ERROR_COLOR)
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    try:
        summary = format_summary(await asyncio.to_thread(get_store().summary, "24h"))
    except Exception:
        logger.exception("Falha ao montar o resumo do GitHub")
        summary = "Resumo indisponível no momento."

    ttl_min = settings.github_dashboard_ttl_min
    token = dashboard_auth.sign(str(interaction.user.id), ttl_min * 60)
    url = f"{settings.resolved_public_base_url()}/github?t={token}"

    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Abrir dashboard ao vivo", style=discord.ButtonStyle.link, url=url))
    description = f"**Últimas 24h**\n{summary}\n\nO link expira em {ttl_min} min e é só seu."
    await interaction.followup.send(embed=_embed(f"GitHub · {settings.github_owner}", description), view=view, ephemeral=True)


def register_github_command(tree: discord.app_commands.CommandTree) -> None:
    tree.add_command(
        discord.app_commands.Command(
            name="github",
            description="Resumo do GitHub e link do dashboard ao vivo",
            callback=open_github,
        )
    )
