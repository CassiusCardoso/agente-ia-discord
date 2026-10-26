"""Cliente do Bot do Discord integrado com LangGraph ReAct, Guardrails de Segurança e Métricas.

Conceito-Chave para a Certificação Oracle:
- Session Management & Multi-Tenancy:
  Múltiplos usuários interagindo simultaneamente possuem seus estados isolados
  através de IDs de sessão únicos (thread_id no LangGraph).
- Asynchronous Event-Driven Architecture:
  O runtime assíncrono (asyncio + discord.py) processa eventos de múltiplos canais
  sem bloqueio de I/O.
- Guardrails e Observabilidade em Produção:
  Intercepção prévia de Prompt Injection / vazamento de PII e telemetria contínua.
"""

import logging
import os
import re
import time
import uuid
from typing import List, Optional
import discord
from discord import app_commands
from src.config import settings
from langgraph.checkpoint.memory import InMemorySaver
from src.agent.graph import create_agent
from src.agent.memory import ThreadExpiry
from src.agent.runtime import AgentTimeoutError, invoke_with_timeout
from src.core.llm_factory import format_message_content, describe_chain
from src.core.llm_telemetry import summarize_turn_usage
from src.core.security import security_guardrails, filter_output, mask_secrets
from src.core.rate_limiter import SlidingWindowRateLimiter
from src.core.metrics import metrics_collector
from src.core.cost_tracker import cost_tracker
from src.bot.ui_components import create_acme_embed, ACMEView
from src.bot.jira_views import register_jira_command, register_jira_components
from src.bot.github_views import register_github_command
from src.bot.chamados_views import (
    is_chamado_thread,
    register_chamados_commands,
    register_chamados_components,
    register_chamados_loop,
)

logger = logging.getLogger(__name__)

# Limite de mensagens por usuário (Fase 4): protege o crédito contra abuso/laços de script.
rate_limiter = SlidingWindowRateLimiter(
    max_events=settings.rate_limit_messages,
    window_s=settings.rate_limit_window_s,
)


def new_error_reference() -> str:
    """Código curto (8 hex) que liga a mensagem genérica do usuário ao erro completo no log."""
    return uuid.uuid4().hex[:8]


def friendly_error_description(ref: str) -> str:
    """Texto mostrado ao usuário num erro inesperado: nada da exceção original (pode ter URL de billing, chave...)."""
    return (
        "Não consegui processar sua solicitação agora. Tente novamente em instantes.\n"
        f"Se o problema persistir, informe ao suporte o código `{ref}`."
    )


def log_operational_error(ref: str, exc: BaseException) -> None:
    """Grava o erro completo no log (com segredos mascarados) sob o código de correlação."""
    detalhe = mask_secrets(f"{type(exc).__name__}: {exc}")
    logger.error("Erro operacional [ref=%s] %s", ref, detalhe)


def apply_output_filter(text: str) -> str:
    """Camada 4: mascara PII/segredos na resposta do agente antes de ir ao Discord.

    Registra no log (sem o conteúdo sensível) e na métrica quando algo foi mascarado.
    """
    if not settings.output_filter_enabled:
        return text
    filtrado, flags = filter_output(text)
    if flags:
        logger.warning("Filtro de saída mascarou conteúdo na resposta do agente: %s", ",".join(flags))
        metrics_collector.record_guardrail_event("output_masked")
    return filtrado



def clean_discord_message(content: str, bot_id: Optional[int] = None) -> str:
    """Remove menções do bot (<@ID> ou <@!ID>) do início ou meio da mensagem."""
    if bot_id:
        content = re.sub(rf"<@!?{bot_id}>", "", content)
    # Remove qualquer menção genérica de bot restante
    content = re.sub(r"<@!?\d+>", "", content)
    return content.strip()


def split_discord_response(text: str, max_chars: int = 1900) -> List[str]:
    """Divide respostas longas para respeitar o limite de 2000 caracteres do Discord."""
    if len(text) <= max_chars:
        return [text]

    chunks = []
    current_chunk = ""
    for line in text.splitlines(keepends=True):
        if len(current_chunk) + len(line) <= max_chars:
            current_chunk += line
        else:
            if current_chunk:
                chunks.append(current_chunk)
            current_chunk = line

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


class EnterpriseAIBot(discord.Client):
    def __init__(self, **options):
        super().__init__(**options)
        # Checkpointer explícito: o ThreadExpiry apaga as threads inativas (TTL) para conter a RAM
        self.checkpointer = InMemorySaver()
        self.agent = create_agent(checkpointer=self.checkpointer)
        self.thread_expiry = ThreadExpiry(self.checkpointer, ttl_hours=settings.agent_thread_ttl_h)
        self.tree = app_commands.CommandTree(self)
        register_jira_command(self.tree)
        register_github_command(self.tree)
        register_chamados_commands(self.tree)

    async def setup_hook(self):
        """Registra views/itens persistentes do menu Jira e sincroniza os slash commands."""
        register_jira_components(self)
        register_chamados_components(self)
        register_chamados_loop(self)
        self.add_view(ACMEView())
        # DISCORD_GUILD_ID (opcional): sync no servidor = instantâneo (dev/homologação).
        # Sem ela: sync global (produção; propaga para todos os servidores onde o bot está).
        guild_id = os.environ.get("DISCORD_GUILD_ID", "").strip()
        try:
            if guild_id.isdigit():
                guild = discord.Object(id=int(guild_id))
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
                logger.info("Slash commands sincronizados no servidor %s: %d", guild_id, len(synced))
            else:
                synced = await self.tree.sync()
                logger.info("Slash commands sincronizados globalmente: %d", len(synced))
        except Exception:
            logger.exception("Falha ao sincronizar slash commands (/jira indisponível até o próximo restart)")

    async def on_ready(self):
        print("=" * 60)
        print(f"🤖 Bot conectado ao Discord com sucesso!")
        print(f"Nome do Bot: {self.user.name} (ID: {self.user.id})")
        print(f"🧠 Cadeia de LLM: {describe_chain()} | Fallback={settings.enable_llm_fallbacks}")
        print("Aguardando mensagens e menções nos servidores...")
        print("=" * 60)

    async def on_message(self, message: discord.Message):
        # Ignora mensagens de bots (inclusive o próprio bot) para evitar loops
        if message.author.bot:
            return

        # Tópicos de chamado são conversa entre pessoas: a LLM não participa
        if isinstance(message.channel, discord.Thread) and is_chamado_thread(message.channel.id):
            return

        t_start = time.time()
        print(f"\n📩 Mensagem recebida de [{message.author.name}]: '{message.content}'")

        is_dm = isinstance(message.channel, discord.DMChannel)
        is_mentioned = self.user in message.mentions
        is_thread = isinstance(message.channel, discord.Thread)

        # Só responde se for DM, menção explícita ou mensagem dentro de thread
        if not (is_dm or is_mentioned or is_thread):
            print("ℹ️ Mensagem em canal público ignorada (o bot não foi marcado com @. Para chamar, use @NomeDoBot).")
            return

        pergunta_limpa = clean_discord_message(message.content, self.user.id)
        if not pergunta_limpa:
            print("ℹ️ Apenas a menção foi enviada. Enviando saudação com menu.")
            embed = create_acme_embed(
                title="Central de Atendimento",
                description=(
                    "Olá! Sou o Assistente Virtual da **" + settings.company_name() + "**.\n\n"
                    "Estou à disposição para responder sobre políticas internas, benefícios, plano de carreira, rituais Scrum. Para sprint e backlog do Jira, use `/jira`.\n\n"
                    "👉 **Utilize os botões abaixo** para consultas rápidas ou faça sua pergunta diretamente!"
                )
            )
            await message.reply(embed=embed, view=ACMEView())
            return

        print(f"⚙️ Pergunta reconhecida: '{pergunta_limpa}'")

        # Define canal de resposta e ID de sessão isolado para cada usuário/chamado
        target_channel = message.channel
        
        if is_dm:
            session_id = f"discord_dm_{message.author.id}"
            print(f"🔒 Canal Privado (DM). Session ID: {session_id}")
        elif is_thread:
            session_id = f"discord_thread_{message.channel.id}"
            print(f"🧵 Thread Existente. Session ID: {session_id}")
        else:
            try:
                thread_name = f"Suporte: {message.author.display_name}"
                target_channel = await message.create_thread(
                    name=thread_name,
                    auto_archive_duration=60
                )
                session_id = f"discord_thread_{target_channel.id}"
                print(f"🧵 Nova Thread criada: '{thread_name}'. Session ID: {session_id}")
            except Exception as e:
                session_id = f"discord_channel_{message.channel.id}_user_{message.author.id}"
                print(f"⚠️ Não foi possível criar thread ({e}). Respondendo no canal aberto.")

        # Comandos de Ajuda e Menu Interativo
        cmd = pergunta_limpa.lower().strip()
        if cmd in ["/ajuda", "!ajuda", "ajuda", "help", "!help", "/help", "menu", "!menu"]:
            embed = create_acme_embed(
                title="Menu de Ajuda & Autoatendimento",
                description=(
                    "Bem-vindo à Central de Autoatendimento da **" + settings.company_name() + "**!\n\n"
                    "**Atalhos Rápidos:**\n"
                    "Clique nos botões abaixo para obter dados instantâneos sobre Benefícios, Carreira, Scrum e Jira.\n\n"
                    "**Comandos Administrativos:**\n"
                    "• `!metricas` ou `/metricas` — Telemetria operacional de latência, tokens e requisições.\n"
                    "• `!custos` ou `!status` — Painel FinOps com consumo e estimativa de economia.\n\n"
                    "**Perguntas Livres:**\n"
                    "Você também pode perguntar livremente no chat, como: *'Como funciona o reembolso de certificações?'*, *'Qual a pontuação de histórias no Scrum?'*.\n\n"
                    "**Jira:**\n"
                    "Use o botão **📌 Jira** ou o comando `/jira` para ver sprint e backlog dos projetos."
                )
            )
            await target_channel.send(embed=embed, view=ACMEView())
            return

        # Comandos administrativos diretos
        if cmd in ["/custos", "!custos", "custos", "/status", "!status", "status", "saldo"]:
            relatorio = cost_tracker.format_discord_summary()
            embed = create_acme_embed(
                title="FinOps & Monitoramento de Custos",
                description=relatorio
            )
            await target_channel.send(embed=embed)
            print("📊 Relatório de custos exibido no Discord via Embed.")
            return

        if cmd in ["/metricas", "!metricas", "metricas", "/telemetria", "!telemetria", "telemetria"]:
            metrics_data = metrics_collector.get_metrics()
            lat = metrics_data["latency"]
            tools = metrics_data["tools"]
            provs = metrics_data["provider_distribution"]
            desc_metrics = (
                f"• **Total de Mensagens Processadas:** `{metrics_data['total_messages']}`\n"
                f"• **Latência Média:** `{lat['avg_ms']:.1f}ms` (p95: `{lat['p95_ms']:.1f}ms`)\n"
                f"• **Tokens Totais Utilizados:** `{metrics_data['tokens']['total_tokens']:,}`\n"
                f"• **Divisão LLM:** Groq LPU: `{provs['groq_requests']}` ({provs['groq_share_percent']}%) | Gemini: `{provs['gemini_requests']}` ({provs['gemini_share_percent']}%)\n"
                f"• **Taxa de Sucesso em Ferramentas:** `{tools['success_rate_percent']}%` ({tools['successful_calls']}/{tools['total_calls']} execuções)\n"
                f"• **Monitor Web Dashboard:** Disponível em `/dashboard`"
            )
            embed = create_acme_embed(
                title="Telemetria & Métricas Operacionais",
                description=desc_metrics
            )
            await target_channel.send(embed=embed)
            print("📈 Relatório de telemetria exibido no Discord via Embed.")
            return

        # Limite de uso por usuário: fica DEPOIS de !ajuda/!custos/!metricas (não gastam LLM) e
        # ANTES do agente (cada mensagem seguinte custa chamadas pagas). Bloqueada não vira métrica de LLM.
        permitido, espera_s = rate_limiter.check(message.author.id)
        if not permitido:
            metrics_collector.record_guardrail_event("rate_limited")
            segundos = max(1, int(espera_s + 0.999))
            logger.warning("Rate limit atingido por usuario %s (espera %ds)", message.author.id, segundos)
            embed_rl = create_acme_embed(
                title="Calma, muitas mensagens",
                description=(
                    f"Você atingiu o limite de {settings.rate_limit_messages} mensagens a cada "
                    f"{settings.rate_limit_window_s:.0f}s. Aguarde cerca de **{segundos}s** e tente de novo."
                ),
                color=0xF59E0B
            )
            await target_channel.send(embed=embed_rl)
            return

        # 🛡️ Guardrails de Segurança (Anti-Prompt Injection, Sanitização e Mascaramento de PII)
        sec_result = security_guardrails.validate_and_sanitize(pergunta_limpa)
        if not sec_result.is_safe:
            metrics_collector.record_message(
                latency_ms=(time.time() - t_start) * 1000,
                provider=settings.llm_provider,
                success=False
            )
            print(f"🛡️ Bloqueio de Segurança: {sec_result.violation_reason}")
            embed = create_acme_embed(
                title="Aviso de Segurança Corporativa",
                description=(
                    "Sua solicitação foi bloqueada pelas políticas de segurança institucionais da " + settings.company_name() + " "
                    "(tentativa de injeção de instruções ou violação de integridade)."
                ),
                color=0xDC2626  # Vermelho Alerta
            )
            await target_channel.send(embed=embed)
            return

        prompt_para_agente = sec_result.masked_text

        config = {"configurable": {"thread_id": session_id}}

        # Indicador visual nativo "Bot está digitando..."
        print("🤖 Agente raciocinando e buscando ferramentas...")
        t_agent_start = time.time()
        async with target_channel.typing():
            try:
                # Invocação assíncrona do agente LangGraph
                # (com prazo máximo: se o provedor travar, o "digitando..." não dura para sempre)
                self.thread_expiry.touch(session_id)
                self.thread_expiry.maybe_sweep()
                response = await invoke_with_timeout(
                    self.agent,
                    {"messages": [("user", prompt_para_agente)]},
                    config,
                    settings.agent_timeout_s,
                )
                t_agent_end = time.time()
                inference_time = t_agent_end - t_agent_start
                latency_ms = inference_time * 1000
                
                # Rastreamento de tokens, custos e métricas
                last_msg = response["messages"][-1]
                # Soma TODAS as chamadas ao LLM do turno (ReAct pode chamar o modelo mais de uma vez)
                turn = summarize_turn_usage(response["messages"])
                prompt_tokens = turn["input_tokens"]
                out_tokens = turn["output_tokens"]

                if prompt_tokens or out_tokens:
                    # Custo por modelo que realmente respondeu (cada um com o seu preço)
                    cost_usd = cost_brl = 0.0
                    for model_used, u in turn["by_model"].items():
                        info = cost_tracker.track_usage(u["input_tokens"], u["output_tokens"], model_name=model_used)
                        cost_usd += info["request_cost_usd"]
                        cost_brl += info["request_cost_brl"]
                    modelos = ", ".join(turn["models"]) or "desconhecido"
                    print(f"📊 [FinOps: {prompt_tokens + out_tokens} tokens ({prompt_tokens} in / {out_tokens} out) em {turn['llm_calls']} chamada(s) | Modelo: {modelos} | Custo req: ${cost_usd:.5f} (~R$ {cost_brl:.4f})]")

                metrics_collector.record_message(
                    latency_ms=latency_ms,
                    provider=turn["provider"] or settings.llm_provider,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=out_tokens,
                    success=True
                )

                texto_resposta = apply_output_filter(format_message_content(last_msg.content))
                partes = split_discord_response(texto_resposta, max_chars=3800)

                for i, parte in enumerate(partes):
                    embed_title = "Atendimento Corporativo" if len(partes) == 1 else f"Atendimento Corporativo ({i+1}/{len(partes)})"
                    embed = create_acme_embed(
                        title=embed_title,
                        description=parte,
                        latency_ms=latency_ms if i == len(partes) - 1 else None
                    )
                    await target_channel.send(embed=embed)
                
                t_total = time.time() - t_start
                print(f"✅ Resposta enviada com sucesso no Discord via Embed! [Inferência: {inference_time:.2f}s | Total: {t_total:.2f}s]")

            except AgentTimeoutError:
                metrics_collector.record_message(
                    latency_ms=(time.time() - t_start) * 1000,
                    provider=settings.llm_provider,
                    success=False
                )
                print(f"⏱️ Timeout do agente (> {settings.agent_timeout_s:.0f}s) na sessão {session_id}")
                # A execução cancelada pode ter deixado uma tool call sem resposta no estado:
                # descarta a memória desta thread para a próxima mensagem não quebrar no provedor.
                self.thread_expiry.forget(session_id)
                embed_timeout = create_acme_embed(
                    title="Demorei demais",
                    description="Não consegui responder a tempo. Tente novamente em instantes; "
                                "se o problema persistir, reformule a pergunta.",
                    color=0xDC2626
                )
                await target_channel.send(embed=embed_timeout)

            except Exception as e:
                metrics_collector.record_message(
                    latency_ms=(time.time() - t_start) * 1000,
                    provider=settings.llm_provider,
                    success=False
                )
                # Nunca exibir str(e) ao usuário: o detalhe vai só para o log, ligado ao código de referência
                ref = new_error_reference()
                log_operational_error(ref, e)
                print(f"❌ Erro operacional [ref={ref}]: {mask_secrets(str(e))}")
                embed_err = create_acme_embed(
                    title="Erro Operacional",
                    description=friendly_error_description(ref),
                    color=0xDC2626
                )
                await target_channel.send(embed=embed_err)


def build_discord_bot() -> EnterpriseAIBot:
    """Configura intents obrigatórios e instancia o bot."""
    intents = discord.Intents.default()
    intents.message_content = True  # Requer Privileged Gateway Intent no Developer Portal
    return EnterpriseAIBot(intents=intents)
