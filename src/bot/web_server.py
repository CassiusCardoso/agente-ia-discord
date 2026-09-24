"""Servidor Web HTTP ultraleve para probes de saúde do Render e métricas."""

import os
from aiohttp import web
from src.core.cost_tracker import cost_tracker


async def handle_root(request: web.Request) -> web.Response:
    """Endpoint raiz exibindo o status geral e o resumo de custos."""
    summary = cost_tracker.get_summary()
    return web.json_response({
        "status": "online",
        "service": "Agente IA Corporativo (Discord Bot)",
        "finops_summary": summary
    })


async def handle_health(request: web.Request) -> web.Response:
    """Health check probe utilizado pelo Render para manter o serviço ativo 24/7."""
    return web.json_response({
        "status": "healthy",
        "service": "agente-discord"
    })


def create_web_app() -> web.Application:
    """Cria a aplicação aiohttp com as rotas de saúde e status."""
    app = web.Application()
    app.router.add_get("/", handle_root)
    app.router.add_get("/health", handle_health)
    return app


async def start_web_server(port: int = 8080) -> web.AppRunner:
    """Inicializa o servidor HTTP assíncrono na porta configurada."""
    app = create_web_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"🌐 Servidor HTTP de saúde ativo na porta {port} (Pronto para o Render)")
    return runner
