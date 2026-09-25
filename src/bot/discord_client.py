"""Cliente do Bot do Discord integrado com LangGraph ReAct.

Conceito-Chave para a Certificação Oracle:
- Session Management & Multi-Tenancy:
  Múltiplos usuários interagindo simultaneamente possuem seus estados isolados
  através de IDs de sessão únicos (thread_id no LangGraph).
- Asynchronous Event-Driven Architecture:
  O runtime assíncrono (asyncio + discord.py) processa eventos de múltiplos canais
  sem bloqueio de I/O.
"""

import re
import time
from typing import List, Optional
import discord
from src.config import settings
from src.agent.graph import create_agent
from src.core.llm_factory import format_message_content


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
        self.agent = create_agent()

    async def on_ready(self):
        print("=" * 60)
        print(f"🤖 Bot conectado ao Discord com sucesso!")
        print(f"Nome do Bot: {self.user.name} (ID: {self.user.id})")
        groq_status = f"Ativo ({settings.groq_model})" if settings.groq_api_key else "Inativo"
        gemini_status = f"Ativo ({settings.default_model})" if settings.gemini_api_key else "Inativo"
        print(f"🧠 Provedores: Groq={groq_status} | Gemini={gemini_status} | Fallback={settings.enable_llm_fallbacks}")
        print("Aguardando mensagens e menções nos servidores...")
        print("=" * 60)

    async def on_message(self, message: discord.Message):
        # Ignora mensagens de bots (inclusive o próprio bot) para evitar loops
        if message.author.bot:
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
            print("ℹ️ Apenas a menção foi enviada. Enviando saudação.")
            await message.reply("Olá! Em que posso ajudar você hoje?")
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

        # Comando especial administrativo de consulta de custos
        if pergunta_limpa.lower().strip() in ["/custos", "custos", "/status", "status", "saldo"]:
            from src.core.cost_tracker import cost_tracker
            relatorio = cost_tracker.format_discord_summary()
            await target_channel.send(relatorio)
            print("📊 Relatório de custos exibido no Discord.")
            return

        config = {"configurable": {"thread_id": session_id}}

        # Indicador visual nativo "Bot está digitando..."
        print("🤖 Agente raciocinando e buscando ferramentas...")
        t_agent_start = time.time()
        async with target_channel.typing():
            try:
                # Invocação assíncrona do agente LangGraph
                response = await self.agent.ainvoke(
                    {"messages": [("user", pergunta_limpa)]},
                    config=config
                )
                t_agent_end = time.time()
                inference_time = t_agent_end - t_agent_start
                
                # Rastreamento de tokens e custos (apenas no console do servidor)
                from src.core.cost_tracker import cost_tracker
                last_msg = response["messages"][-1]
                usage = getattr(last_msg, "usage_metadata", None) or {}
                prompt_tokens = usage.get("input_tokens", 0) or usage.get("prompt_token_count", 0)
                out_tokens = usage.get("output_tokens", 0) or usage.get("candidates_token_count", 0)
                
                if prompt_tokens or out_tokens:
                    cost_info = cost_tracker.track_usage(prompt_tokens, out_tokens, model_name=settings.default_model)
                    print(f"📊 [FinOps: {cost_info['total_tokens']} tokens ({prompt_tokens} in / {out_tokens} out) | Custo req: ${cost_info['request_cost_usd']:.5f} (~R$ {cost_info['request_cost_brl']:.4f})]")

                texto_resposta = format_message_content(last_msg.content)
                partes = split_discord_response(texto_resposta)

                for parte in partes:
                    await target_channel.send(parte)
                
                t_total = time.time() - t_start
                print(f"✅ Resposta enviada com sucesso no Discord! [Inferência: {inference_time:.2f}s | Total: {t_total:.2f}s]")

            except Exception as e:
                erro_msg = f"❌ Ocorreu um erro ao processar sua solicitação: {str(e)}"
                print(f"❌ Erro ao enviar resposta: {e}")
                await target_channel.send(erro_msg)


def build_discord_bot() -> EnterpriseAIBot:
    """Configura intents obrigatórios e instancia o bot."""
    intents = discord.Intents.default()
    intents.message_content = True  # Requer Privileged Gateway Intent no Developer Portal
    return EnterpriseAIBot(intents=intents)
