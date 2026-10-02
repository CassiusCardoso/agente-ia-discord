"""Servidor Web HTTP assíncrono para health check do Render, métricas em tempo real e inspeção de RAG.

Conceito-Chave para a Certificação Oracle e Operações Cloud:
- Health Probes (Liveness & Readiness):
  Permitem que orquestradores (Kubernetes, Render, OCI Container Instances)
  garantam alta disponibilidade reiniciando instâncias não saudáveis.
- Observabilidade em Tempo Real:
  Endpoints dedicados (/api/metrics, /api/rag-inspect) para telemetria FinOps e auditoria de RAG.
"""

import os
import time
from typing import Dict, Any
from aiohttp import web
from src.core.cost_tracker import cost_tracker
from src.core.metrics import metrics_collector
from src.rag.vector_store import PolicyVectorStore
from src.bot.github_routes import register_github_routes


PRIVATE_PATHS = ("/github", "/api/github/", "/webhooks/")


@web.middleware
async def cors_middleware(request: web.Request, handler) -> web.Response:
    """Habilita Cross-Origin Resource Sharing (CORS) para suportar consumo pelo Dashboard Web."""
    if request.path.startswith(PRIVATE_PATHS):
        return await handler(request)  # dashboard do GitHub: sem CORS aberto
    if request.method == "OPTIONS":
        response = web.Response(status=200)
    else:
        try:
            response = await handler(request)
        except web.HTTPException as ex:
            response = ex

    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    return response


async def handle_root(request: web.Request) -> web.Response:
    """Endpoint raiz exibindo o status geral, resumo de telemetria e FinOps da ACME Consultoria."""
    finops_summary = cost_tracker.get_summary()
    telemetry_summary = metrics_collector.get_metrics()
    
    return web.json_response({
        "status": "online",
        "service": "ACME Consultoria - Agente IA Corporativo",
        "finops_summary": finops_summary,
        "telemetry_summary": telemetry_summary,
        "endpoints": {
            "health": "/health",
            "metrics": "/api/metrics",
            "rag_inspect": "/api/rag-inspect"
        }
    })


async def handle_health(request: web.Request) -> web.Response:
    """Health check probe utilizado pelo Render/OCI para manter o serviço ativo 24/7."""
    return web.json_response({
        "status": "healthy",
        "service": "agente-discord",
        "timestamp": time.time()
    })


async def handle_metrics(request: web.Request) -> web.Response:
    """
    Endpoint de telemetria e métricas em tempo real para o Dashboard Web.
    Retorna contagem de mensagens, tempo de resposta (média, min, max, p95),
    contagem de tokens, divisão Groq vs Gemini e taxa de sucesso de tools.
    """
    metrics_data = metrics_collector.get_metrics()
    finops_data = cost_tracker.get_summary()

    return web.json_response({
        "status": "online",
        "service": "ACME Consultoria - Agente IA Corporativo",
        "timestamp": time.time(),
        "telemetry": metrics_data,
        "finops": finops_data,
    })


async def handle_rag_inspect(request: web.Request) -> web.Response:
    """
    Endpoint de inspeção e auditoria da base de conhecimento vetorial (RAG) da ACME Consultoria.
    Suporta:
    - GET /api/rag-inspect: Visão geral da coleção, total de fragmentos e fontes indexadas.
    - GET /api/rag-inspect?q=beneficios&k=3: Teste de busca semântica em tempo real com scores.
    """
    query = request.query.get("q") or request.query.get("query")
    k_param = request.query.get("k") or request.query.get("top_k") or "3"
    
    try:
        k = max(1, min(20, int(k_param)))
    except ValueError:
        k = 3

    try:
        store = PolicyVectorStore()

        # Cenário 1: Busca Semântica em tempo real para auditoria
        if query:
            results_with_scores = store.similarity_search_with_score(query, k=k)
            matches = []
            for doc, score in results_with_scores:
                matches.append({
                    "score": round(float(score), 4),
                    "source": doc.metadata.get("source", "desconhecido"),
                    "category": doc.metadata.get("category", "Geral"),
                    "chunk_index": doc.metadata.get("chunk_index", 0),
                    "content": doc.page_content,
                })

            return web.json_response({
                "status": "success",
                "mode": "semantic_search",
                "query": query,
                "top_k": k,
                "total_results": len(matches),
                "results": matches,
            })

        # Cenário 2: Estatísticas e catálogo de fragmentos da base vetorial
        total_chunks = 0
        try:
            total_chunks = store.store._collection.count()
        except Exception:
            pass

        sources_summary: Dict[str, Dict[str, Any]] = {}
        sample_chunks = []

        try:
            data = store.store.get(include=["metadatas", "documents"], limit=200)
            metas = data.get("metadatas") or []
            docs = data.get("documents") or []
            
            for i, meta in enumerate(metas):
                if meta:
                    src = meta.get("source", "desconhecido")
                    cat = meta.get("category", "Políticas ACME")
                    if src not in sources_summary:
                        sources_summary[src] = {"category": cat, "chunks": 0}
                    sources_summary[src]["chunks"] += 1

                    if len(sample_chunks) < 3:
                        content_preview = docs[i][:180] + "..." if i < len(docs) and len(docs[i]) > 180 else (docs[i] if i < len(docs) else "")
                        sample_chunks.append({
                            "source": src,
                            "category": cat,
                            "chunk_index": meta.get("chunk_index", 0),
                            "preview": content_preview
                        })
        except Exception:
            pass

        return web.json_response({
            "status": "success",
            "mode": "collection_inspection",
            "collection_name": store.collection_name,
            "persist_directory": store.persist_directory,
            "total_chunks": total_chunks,
            "indexed_sources_count": len(sources_summary),
            "sources": sources_summary,
            "sample_chunks": sample_chunks,
        })

    except Exception as e:
        return web.json_response({
            "status": "error",
            "message": f"Falha ao inspecionar RAG: {str(e)}"
        }, status=500)


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>ACME Consultoria | Observabilidade & Telemetria IA</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <script src="https://cdn.jsdelivr.net/npm/apexcharts"></script>
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
    <script>
        tailwind.config = {
            theme: {
                extend: {
                    colors: {
                        acme: {
                            DEFAULT: '#1E40AF',
                            dark: '#1E3A8A',
                            light: '#3B82F6'
                        }
                    }
                }
            }
        }
    </script>
</head>
<body class="bg-slate-900 text-slate-100 min-h-screen font-sans">
    <header class="border-b border-slate-800 bg-slate-950/80 backdrop-blur sticky top-0 z-50">
        <div class="max-w-7xl mx-auto px-6 py-4 flex items-center justify-between">
            <div class="flex items-center space-x-3">
                <div class="w-10 h-10 rounded-xl bg-gradient-to-tr from-blue-700 to-indigo-500 flex items-center justify-center font-bold text-lg shadow-lg shadow-blue-500/20">
                    L1
                </div>
                <div>
                    <h1 class="text-xl font-bold tracking-tight text-white flex items-center gap-2">
                        ACME Consultoria
                        <span class="text-xs px-2 py-0.5 rounded-full bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 font-medium">Railway 24/7</span>
                    </h1>
                    <p class="text-xs text-slate-400">Dashboard de Observabilidade do Agente IA & Base Vetorial RAG</p>
                </div>
            </div>
            <div class="flex items-center gap-4 text-sm">
                <a href="/api/metrics" target="_blank" class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs font-mono transition">API JSON</a>
                <a href="https://sua-empresa.atlassian.net" target="_blank" class="px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold transition flex items-center gap-1.5">
                    <i class="fa-brands fa-jira"></i> Jira ACME
                </a>
            </div>
        </div>
    </header>

    <main class="max-w-7xl mx-auto px-6 py-8 space-y-8">
        <!-- Cards Superiores -->
        <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-5">
            <div class="bg-slate-800/60 border border-slate-700/60 rounded-2xl p-5 shadow-xl">
                <div class="flex items-center justify-between text-slate-400 text-sm font-medium mb-3">
                    <span>Motor Primário</span>
                    <i class="fa-solid fa-bolt text-amber-400"></i>
                </div>
                <div class="text-2xl font-bold text-white tracking-tight">Groq LPU</div>
                <div class="text-xs text-emerald-400 mt-2 flex items-center gap-1">
                    <i class="fa-solid fa-shield-halved"></i> Retaguarda: Gemini 3.5 Flash
                </div>
            </div>

            <div class="bg-slate-800/60 border border-slate-700/60 rounded-2xl p-5 shadow-xl">
                <div class="flex items-center justify-between text-slate-400 text-sm font-medium mb-3">
                    <span>Latência Média</span>
                    <i class="fa-solid fa-stopwatch text-blue-400"></i>
                </div>
                <div id="val-latency" class="text-2xl font-bold text-white tracking-tight">~450 ms</div>
                <div id="val-p95" class="text-xs text-slate-400 mt-2">P95: ~680 ms</div>
            </div>

            <div class="bg-slate-800/60 border border-slate-700/60 rounded-2xl p-5 shadow-xl">
                <div class="flex items-center justify-between text-slate-400 text-sm font-medium mb-3">
                    <span>Base Curada (ChromaDB)</span>
                    <i class="fa-solid fa-database text-purple-400"></i>
                </div>
                <div id="val-chunks" class="text-2xl font-bold text-white tracking-tight">174 Chunks</div>
                <div class="text-xs text-purple-400 mt-2">15 Documentos ACME Indexados</div>
            </div>

            <div class="bg-slate-800/60 border border-slate-700/60 rounded-2xl p-5 shadow-xl">
                <div class="flex items-center justify-between text-slate-400 text-sm font-medium mb-3">
                    <span>FinOps & Economia</span>
                    <i class="fa-solid fa-sack-dollar text-emerald-400"></i>
                </div>
                <div class="text-2xl font-bold text-emerald-400 tracking-tight">100% Free</div>
                <div class="text-xs text-slate-400 mt-2">Embeddings ONNX + Groq Grátis</div>
            </div>
        </div>

        <!-- Seção de Gráficos e RAG Explorer -->
        <div class="grid grid-cols-1 lg:grid-cols-3 gap-8">
            <div class="bg-slate-800/60 border border-slate-700/60 rounded-2xl p-6 shadow-xl flex flex-col justify-between">
                <div>
                    <h2 class="text-lg font-bold text-white mb-2">Divisão de Provedores</h2>
                    <p class="text-xs text-slate-400 mb-6">Tráfego atendido pelo primário vs fallback</p>
                    <div id="chart-models"></div>
                </div>
                <div class="border-t border-slate-700/60 pt-4 mt-4 text-xs text-slate-400 flex justify-between">
                    <span>Groq LPU (GPT-OSS 120B)</span>
                    <span class="text-emerald-400 font-semibold">Prioritário</span>
                </div>
            </div>

            <div class="lg:col-span-2 bg-slate-800/60 border border-slate-700/60 rounded-2xl p-6 shadow-xl space-y-4">
                <div class="flex items-center justify-between">
                    <div>
                        <h2 class="text-lg font-bold text-white">Explorador Semântico de Vetores (ChromaDB)</h2>
                        <p class="text-xs text-slate-400">Teste em tempo real a recuperação de fragmentos da base ACME</p>
                    </div>
                    <span class="text-xs px-2.5 py-1 rounded-lg bg-blue-500/10 text-blue-400 border border-blue-500/20 font-mono">384 Dimensões</span>
                </div>

                <div class="flex gap-2">
                    <input id="rag-input" type="text" placeholder="Ex: benefícios flash, plano de carreira, rituais scrum, regras de férias..." class="flex-1 bg-slate-900 border border-slate-700 rounded-xl px-4 py-3 text-sm focus:outline-none focus:border-blue-500 transition text-white placeholder-slate-500">
                    <button onclick="runRagSearch()" class="px-5 py-3 rounded-xl bg-blue-600 hover:bg-blue-500 text-white font-medium text-sm transition flex items-center gap-2">
                        <i class="fa-solid fa-magnifying-glass"></i> Inspecionar
                    </button>
                </div>

                <div id="rag-results" class="space-y-3 max-h-80 overflow-y-auto pr-1">
                    <div class="text-center py-8 text-slate-500 text-sm">
                        Digite uma pergunta ou termo corporativo para visualizar os chunks recuperados com scores de distância vetorial.
                    </div>
                </div>
            </div>
        </div>
    </main>

    <script>
        var chart = new ApexCharts(document.querySelector("#chart-models"), {
            series: [100, 0],
            labels: ['Groq LPU', 'Gemini Fallback'],
            chart: { type: 'donut', height: 260, background: 'transparent' },
            colors: ['#2563EB', '#60A5FA'],
            theme: { mode: 'dark' },
            stroke: { show: false },
            legend: { position: 'bottom' }
        });
        chart.render();

        async function loadMetrics() {
            try {
                const res = await fetch('/api/metrics');
                if (res.ok) {
                    const data = await res.json();
                    const tel = data.telemetry || {};
                    const lat = tel.latency || tel.latency_ms || {};
                    if (lat.avg_ms && lat.avg_ms > 0) {
                        document.getElementById('val-latency').innerText = Math.round(lat.avg_ms) + ' ms';
                        document.getElementById('val-p95').innerText = 'P95: ' + Math.round(lat.p95_ms) + ' ms';
                    }
                    const provs = tel.provider_distribution || {};
                    const groqReq = provs.groq_requests || 0;
                    const geminiReq = provs.gemini_requests || 0;
                    if (groqReq + geminiReq > 0) {
                        chart.updateSeries([groqReq, geminiReq]);
                    }
                }
            } catch(e) {}
        }
        loadMetrics();
        setInterval(loadMetrics, 5000);

        async function runRagSearch() {
            const q = document.getElementById('rag-input').value.trim();
            const container = document.getElementById('rag-results');
            if (!q) return;

            container.innerHTML = '<div class="text-center py-6 text-slate-400 text-sm"><i class="fa-solid fa-spinner fa-spin mr-2"></i>Buscando no ChromaDB...</div>';
            try {
                const res = await fetch('/api/rag-inspect?q=' + encodeURIComponent(q) + '&k=3');
                const data = await res.json();
                if (data.results && data.results.length > 0) {
                    container.innerHTML = '';
                    data.results.forEach(r => {
                        const dist = r.score != null ? r.score.toFixed(3) : 'N/A';
                        container.innerHTML += `
                            <div class="bg-slate-900/90 border border-slate-700/80 rounded-xl p-4 text-xs space-y-2">
                                <div class="flex items-center justify-between text-slate-400">
                                    <span class="font-semibold text-blue-400 font-mono"><i class="fa-regular fa-file-lines mr-1.5"></i>${r.source}</span>
                                    <span class="px-2 py-0.5 rounded bg-slate-800 text-emerald-400 font-mono">Distância L2: ${dist}</span>
                                </div>
                                <p class="text-slate-200 leading-relaxed">${r.content}</p>
                            </div>
                        `;
                    });
                } else {
                    container.innerHTML = '<div class="text-center py-6 text-slate-400 text-sm">Nenhum fragmento encontrado.</div>';
                }
            } catch(err) {
                container.innerHTML = '<div class="text-center py-6 text-red-400 text-sm">Erro ao consultar API de vetores.</div>';
            }
        }
    </script>
</body>
</html>
"""


async def handle_dashboard(request: web.Request) -> web.Response:
    """Renderiza a interface visual do Dashboard Web com métricas em tempo real e explorador de RAG."""
    return web.Response(text=DASHBOARD_HTML, content_type="text/html")


def create_web_app() -> web.Application:
    """Cria e configura a aplicação aiohttp com rotas de API e middleware de CORS."""
    app = web.Application(middlewares=[cors_middleware])
    app.router.add_get("/", handle_dashboard)
    app.router.add_get("/dashboard", handle_dashboard)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/api/metrics", handle_metrics)
    app.router.add_get("/api/rag-inspect", handle_rag_inspect)
    register_github_routes(app)
    return app


async def start_web_server(port: int = 8080) -> web.AppRunner:
    """Inicializa o servidor HTTP assíncrono na porta configurada."""
    app = create_web_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"🌐 Servidor HTTP de saúde e telemetria ativo na porta {port} (ACME Consultoria)")
    return runner


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    print("=" * 65)
    print(f"🌐 Dashboard Web da ACME Consultoria ativo em:")
    print(f"👉 http://localhost:{port}/dashboard")
    print("=" * 65)
    app = create_web_app()
    web.run_app(app, host="0.0.0.0", port=port)

