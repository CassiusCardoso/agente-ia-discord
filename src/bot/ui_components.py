"""Componentes visuais e interativos de UI para o Bot do Discord da ACME Consultoria.

Inclui:
- create_acme_embed: Discord Rich Embed padronizado com as cores institucionais (#1E40AF).
- ACMEView: Botões interativos para consulta rápida de Benefícios, Plano de Carreira, Rituais Scrum e Jira.
"""

from typing import Optional, List
import discord
from src.config import settings

ACME_COLOR = 0x1E40AF  # Azul Corporativo Tecnológico da ACME


def create_acme_embed(
    title: str,
    description: str,
    fields: Optional[List[dict]] = None,
    source: Optional[str] = None,
    latency_ms: Optional[float] = None,
    color: int = ACME_COLOR,
    compact: bool = False
) -> discord.Embed:
    """Cria um Discord Rich Embed padronizado para a ACME Consultoria.

    Com ``compact=True`` o título não leva o prefixo "ACME Consultoria |" (usado
    no menu do Jira, onde o título é o nome do projeto/sprint) e o rodapé é curto.
    """
    embed = discord.Embed(
        title=f"🏢 {title}" if compact else f"🏢 ACME Consultoria | {title}",
        description=description,
        color=color
    )
    
    if fields:
        for field in fields:
            embed.add_field(
                name=field.get("name", ""),
                value=field.get("value", ""),
                inline=field.get("inline", False)
            )

    # Rodapé institucional com auditoria de fontes e telemetria
    footer_parts = ["ACME Consultoria" if compact else "ACME Consultoria • Inteligência Corporativa"]
    if source:
        footer_parts.append(f"Fonte: {source}")
    if latency_ms is not None:
        footer_parts.append(f"Latência: {latency_ms:.0f}ms")
        
    embed.set_footer(text=" | ".join(footer_parts))
    return embed


class ACMEView(discord.ui.View):
    """Menu com botões de autoatendimento corporativo rápido no Discord."""
    def __init__(self):
        super().__init__(timeout=None)  # View persistente para bot 24/7

    @discord.ui.button(label="💼 Benefícios", style=discord.ButtonStyle.primary, custom_id="btn_acme_beneficios")
    async def btn_beneficios(self, interaction: discord.Interaction, button: discord.ui.Button):
        from src.tools.policy_tools import consultar_politicas_internas
        res = consultar_politicas_internas.invoke({"query": "beneficios oferecidos flash cesta basica convênio"})
        embed = create_acme_embed(
            title="Benefícios & Vantagens",
            description=res[:2000],
            source="beneficios.md"
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="📈 Plano de Carreira", style=discord.ButtonStyle.secondary, custom_id="btn_acme_carreira")
    async def btn_carreira(self, interaction: discord.Interaction, button: discord.ui.Button):
        from src.tools.policy_tools import consultar_politicas_internas
        res = consultar_politicas_internas.invoke({"query": "plano de carreira faixas salariais junior pleno senior estagio"})
        embed = create_acme_embed(
            title="Plano de Carreira & Faixas Salariais",
            description=res[:2000],
            source="plano_de_carreira.md"
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="⏱️ Rituais Scrum", style=discord.ButtonStyle.success, custom_id="btn_acme_scrum")
    async def btn_scrum(self, interaction: discord.Interaction, button: discord.ui.Button):
        from src.tools.policy_tools import consultar_politicas_internas
        res = consultar_politicas_internas.invoke({"query": "rituais scrum planning daily review pontuacao 100 200 pontos"})
        embed = create_acme_embed(
            title="Metodologia & Rituais Scrum",
            description=res[:2000],
            source="informativo_scrum_acme.md / sprint_planning_acme.md"
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="📌 Jira", style=discord.ButtonStyle.danger, custom_id="btn_acme_jira")
    async def btn_jira(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Abre o menu interativo de projetos (resposta pública). Import tardio evita ciclo.
        from src.bot.jira_views import open_menu
        await open_menu(interaction)

    @discord.ui.button(label="🐙 GitHub", style=discord.ButtonStyle.secondary, custom_id="btn_acme_github")
    async def btn_github(self, interaction: discord.Interaction, button: discord.ui.Button):
        from src.bot.github_views import open_github
        await open_github(interaction)
