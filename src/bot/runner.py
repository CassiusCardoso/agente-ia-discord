"""Script principal para inicialização e execução do Bot Discord + Servidor Web (Render)."""

import os
import sys

# Garante suporte a UTF-8/emojis em qualquer terminal (Windows cp1252 / Linux)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

import asyncio
import logging
from src.config import settings
from src.bot.discord_client import build_discord_bot
from src.bot.web_server import start_web_server
from src.rag.vector_store import BaseRealNaoAutorizada, PolicyVectorStore


logger = logging.getLogger(__name__)


async def github_background_tasks():
    """Backfill único (se houver token) e prune horário dos eventos do GitHub."""
    from src.integrations.github.client import run_backfill
    from src.integrations.github.store import get_store

    if settings.github_token and settings.github_owner:
        try:
            added = await asyncio.to_thread(run_backfill)
            logger.info("GitHub: backfill gravou %d eventos", added)
        except Exception:
            logger.exception("GitHub: falha no backfill")
    while True:
        try:
            removed = await asyncio.to_thread(get_store().prune, settings.github_retention_days)
            logger.info("GitHub: prune removeu %d eventos", removed)
        except Exception:
            logger.exception("GitHub: falha no prune")
        await asyncio.sleep(3600)


def setup_knowledge_base():
    """Garante que os documentos da base ativa (RAG_BASE) estejam indexados no banco vetorial."""
    curated_dir = settings.rag_paths()["knowledge_dir"]
    print(f"Base de conhecimento ativa: RAG_BASE={settings.rag_base} ({curated_dir})")
    try:
        store = PolicyVectorStore()
    except BaseRealNaoAutorizada as e:
        # O bot sobe sem o RAG (chamados, Jira e GitHub seguem funcionando); a tool avisa.
        print(f"⚠️ {e}")
        return
    if os.path.isdir(curated_dir):
        count = store.ingest_directory(curated_dir)
        print(f"Base de conhecimento curada indexada: {count} novos fragmentos adicionados ao ChromaDB.")
    elif settings.rag_base == "real":
        policy_file = os.path.join("data", "raw_policies", "politica_trabalho_remoto.md")
        if os.path.exists(policy_file):
            count = store.ingest_file(policy_file)
            print(f"Base de conhecimento validada: {count} fragmentos indexados.")


async def run_services():
    token = settings.discord_bot_token
    if not token or token == "seu_token_discord_aqui":
        print("\n❌ ERRO: DISCORD_BOT_TOKEN não configurado!")
        print("Por favor, edite o arquivo .env e insira o token do seu bot obtido em:")
        print("👉 https://discord.com/developers/applications\n")
        sys.exit(1)

    # Porta HTTP do Render (Render injeta a variável PORT automaticamente - abre de imediato)
    port = int(os.environ.get("PORT", 8080))
    web_runner = await start_web_server(port=port)

    # Inicia a verificação e indexação da base em thread assíncrona para não travar o loop de eventos
    print("Iniciando verificação/indexação da base de conhecimento em background...")
    kb_task = asyncio.create_task(asyncio.to_thread(setup_knowledge_base))

    github_task = asyncio.create_task(github_background_tasks())

    bot = build_discord_bot()
    print("Conectando ao gateway do Discord...")
    try:
        await bot.start(token)
    except KeyboardInterrupt:
        print("\nEncerrando serviços...")
    finally:
        if not kb_task.done():
            kb_task.cancel()
        github_task.cancel()
        await web_runner.cleanup()


def main():
    print("=" * 60)
    print("🤖 Inicializando Agente IA Corporativo (Discord Bot + Health Server)")
    print("=" * 60)
    try:
        asyncio.run(run_services())
    except KeyboardInterrupt:
        print("\nAplicação finalizada pelo usuário.")


if __name__ == "__main__":
    main()
