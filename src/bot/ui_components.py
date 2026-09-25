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
    color: int = ACME_COLOR
) -> discord.Embed:
    """Cria um Discord Rich Embed padronizado para a ACME Consultoria."""
    embed = discord.Embed(
        title=f"🏢 ACME Consultoria | {title}",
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
    footer_parts = ["ACME Consultoria • Inteligência Corporativa"]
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

    @discord.ui.button(label="📌 Jira ACME", style=discord.ButtonStyle.danger, custom_id="btn_acme_jira")
    async def btn_jira(self, interaction: discord.Interaction, button: discord.ui.Button):
        from src.tools.jira_tools import consultar_status_jira
        res = consultar_status_jira.invoke({"chave_ou_projeto": "LOR"})
        embed = create_acme_embed(
            title="Jira Cloud | Tarefas Recentes (LOR)",
            description=res[:2000],
            source="Atlassian Jira Cloud (acme-team)"
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
