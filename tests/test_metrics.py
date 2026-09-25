"""Testes unitários para o módulo de Telemetria e Métricas em Tempo Real (src/core/metrics.py)
e validação dos endpoints da API Web (/api/metrics e /api/rag-inspect).
"""

import json
import asyncio
import threading
import pytest
from aiohttp.test_utils import make_mocked_request
from src.core.metrics import MetricsCollector, metrics_collector
from src.bot.web_server import handle_metrics, handle_rag_inspect, handle_root, handle_health, create_web_app


@pytest.fixture
def fresh_collector():
    """Retorna uma instância isolada do MetricsCollector para testes unitários."""
    collector = MetricsCollector()
    return collector


# ==============================================================================
# 1. Testes de Estado Inicial e Reset
# ==============================================================================

def test_metrics_collector_initial_state(fresh_collector):
    """Valida o estado inicial zerado do coletor de métricas."""
    summary = fresh_collector.get_metrics()
    assert summary["total_messages"] == 0
    assert summary["tokens"]["total_tokens"] == 0
    assert summary["latency"]["avg_ms"] == 0.0
    assert summary["latency"]["p95_ms"] == 0.0
    assert summary["tools"]["total_calls"] == 0
    assert summary["tools"]["success_rate_percent"] == 100.0
    assert summary["provider_distribution"]["groq_share_percent"] == 0.0
    assert summary["provider_distribution"]["gemini_share_percent"] == 0.0


def test_metrics_collector_reset(fresh_collector):
    """Valida que o método reset limpa todas as métricas acumuladas."""
    fresh_collector.record_message(latency_ms=150.0, provider="groq", prompt_tokens=100, completion_tokens=50)
    fresh_collector.record_tool_call("consultar_status_jira", success=True)
    assert fresh_collector.total_messages == 1
    assert fresh_collector.total_tool_calls == 1

    fresh_collector.reset()
    assert fresh_collector.total_messages == 0
    assert fresh_collector.total_tool_calls == 0
    assert len(fresh_collector.latencies_ms) == 0


# ==============================================================================
# 2. Testes de Latência e Tempo de Resposta
# ==============================================================================

def test_record_messages_latency_calculation(fresh_collector):
    """Valida cálculos de média, min, max e p95 de latência."""
    # 5 requisições com latências conhecidas
    latencies = [100.0, 200.0, 300.0, 400.0, 500.0]
    for lat in latencies:
        fresh_collector.record_message(
            latency_ms=lat,
            provider="gemini",
            prompt_tokens=100,
            completion_tokens=50
        )

    summary = fresh_collector.get_metrics()
    lat_stats = summary["latency"]

    assert summary["total_messages"] == 5
    assert lat_stats["min_ms"] == 100.0
    assert lat_stats["max_ms"] == 500.0
    assert lat_stats["avg_ms"] == 300.0
    assert lat_stats["last_ms"] == 500.0
    assert lat_stats["p95_ms"] == 500.0


# ==============================================================================
# 3. Testes de Provedores LLM: Groq vs Gemini
# ==============================================================================

def test_provider_breakdown_groq_vs_gemini(fresh_collector):
    """Valida a divisão precisa de requisições, tokens e percentual de tráfego entre Groq e Gemini."""
    # 3 requisições via Groq
    fresh_collector.record_message(latency_ms=50.0, provider="groq", prompt_tokens=200, completion_tokens=80)
    fresh_collector.record_message(latency_ms=60.0, provider="groq", prompt_tokens=300, completion_tokens=120)
    fresh_collector.record_message(latency_ms=70.0, provider="groq", prompt_tokens=100, completion_tokens=50)

    # 1 requisição via Gemini
    fresh_collector.record_message(latency_ms=180.0, provider="gemini", prompt_tokens=500, completion_tokens=200)

    summary = fresh_collector.get_metrics()
    prov_dist = summary["provider_distribution"]
    providers = summary["providers"]

    # Total de 4 requisições: 3 Groq (75%), 1 Gemini (25%)
    assert prov_dist["groq_requests"] == 3
    assert prov_dist["gemini_requests"] == 1
    assert prov_dist["groq_share_percent"] == 75.0
    assert prov_dist["gemini_share_percent"] == 25.0

    # Validação de contagem de tokens do Groq: (200+300+100)=600 in, (80+120+50)=250 out -> 850 total
    assert providers["groq"]["prompt_tokens"] == 600
    assert providers["groq"]["completion_tokens"] == 250
    assert providers["groq"]["total_tokens"] == 850

    # Validação de contagem de tokens do Gemini
    assert providers["gemini"]["prompt_tokens"] == 500
    assert providers["gemini"]["completion_tokens"] == 200
    assert providers["gemini"]["total_tokens"] == 700

    # Tokens globais acumulados
    assert summary["tokens"]["total_tokens"] == 1550


# ==============================================================================
# 4. Testes de Taxa de Sucesso de Ferramentas (Tools)
# ==============================================================================

def test_tool_execution_metrics_and_success_rate(fresh_collector):
    """Valida registro de ferramentas, taxa de sucesso percentual e falhas com log de erro."""
    # 3 sucessos na ferramenta de políticas
    fresh_collector.record_tool_call("consultar_politicas_internas", success=True, latency_ms=45.0)
    fresh_collector.record_tool_call("consultar_politicas_internas", success=True, latency_ms=50.0)
    fresh_collector.record_tool_call("consultar_politicas_internas", success=True, latency_ms=55.0)

    # 1 sucesso e 1 falha na ferramenta Jira
    fresh_collector.record_tool_call("consultar_status_jira", success=True, latency_ms=120.0)
    fresh_collector.record_tool_call(
        "consultar_status_jira",
        success=False,
        latency_ms=80.0,
        error="HTTP 504 Gateway Timeout no Jira Cloud"
    )

    summary = fresh_collector.get_metrics()
    tools = summary["tools"]

    assert tools["total_calls"] == 5
    assert tools["successful_calls"] == 4
    assert tools["failed_calls"] == 1
    # 4/5 = 80.0%
    assert tools["success_rate_percent"] == 80.0

    # Detalhes por ferramenta
    jira_stats = tools["by_tool"]["consultar_status_jira"]
    assert jira_stats["total_calls"] == 2
    assert jira_stats["successful_calls"] == 1
    assert jira_stats["failed_calls"] == 1
    assert jira_stats["success_rate_percent"] == 50.0
    assert "HTTP 504 Gateway Timeout" in jira_stats["last_error"]

    policy_stats = tools["by_tool"]["consultar_politicas_internas"]
    assert policy_stats["total_calls"] == 3
    assert policy_stats["successful_calls"] == 3
    assert policy_stats["failed_calls"] == 0
    assert policy_stats["success_rate_percent"] == 100.0


# ==============================================================================
# 5. Teste de Concorrência e Thread-Safety
# ==============================================================================

def test_metrics_collector_thread_safety(fresh_collector):
    """Garante integridade dos contadores sob acessos concorrentes via multithreading."""
    num_threads = 10
    iterations_per_thread = 50

    def worker():
        for _ in range(iterations_per_thread):
            fresh_collector.record_message(latency_ms=10.0, provider="groq", prompt_tokens=10, completion_tokens=5)
            fresh_collector.record_tool_call("consultar_status_jira", success=True)

    threads = [threading.Thread(target=worker) for _ in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    expected_total = num_threads * iterations_per_thread
    assert fresh_collector.total_messages == expected_total
    assert fresh_collector.total_tool_calls == expected_total
    assert fresh_collector.total_prompt_tokens == expected_total * 10
    assert fresh_collector.total_completion_tokens == expected_total * 5


# ==============================================================================
# 6. Testes dos Endpoints Web /api/metrics e /api/rag-inspect
# ==============================================================================

def test_api_metrics_endpoint_handler():
    """Valida o endpoint HTTP /api/metrics servindo dados de telemetria ao Dashboard Web."""
    # Popula métrica de teste
    metrics_collector.record_message(latency_ms=120.0, provider="groq", prompt_tokens=150, completion_tokens=50)

    req = make_mocked_request("GET", "/api/metrics")
    response = asyncio.run(handle_metrics(req))
    assert response.status == 200

    data = json.loads(response.text)
    assert data["status"] == "online"
    assert "ACME Consultoria" in data["service"]
    assert "telemetry" in data
    assert "finops" in data
    assert "tokens" in data["telemetry"]
    assert "latency" in data["telemetry"]
    assert "provider_distribution" in data["telemetry"]


def test_api_rag_inspect_collection_handler():
    """Valida o endpoint HTTP /api/rag-inspect retornando metadados da coleção."""
    req = make_mocked_request("GET", "/api/rag-inspect")
    response = asyncio.run(handle_rag_inspect(req))
    assert response.status == 200

    data = json.loads(response.text)
    assert data["status"] == "success"
    assert data["mode"] == "collection_inspection"
    assert "collection_name" in data
    assert "total_chunks" in data
    assert "sources" in data


def test_api_rag_inspect_semantic_search_handler():
    """Valida o endpoint HTTP /api/rag-inspect executando busca semântica com parâmetro q."""
    req = make_mocked_request("GET", "/api/rag-inspect?q=beneficios&k=2")
    response = asyncio.run(handle_rag_inspect(req))
    assert response.status == 200

    data = json.loads(response.text)
    assert data["status"] == "success"
    assert data["mode"] == "semantic_search"
    assert data["query"] == "beneficios"
    assert "results" in data


def test_create_web_app_routes():
    """Valida a criação e registro correto de todas as rotas no app web."""
    app = create_web_app()
    routes = [route.resource.canonical for route in app.router.routes()]
    assert "/" in routes
    assert "/health" in routes
    assert "/api/metrics" in routes
    assert "/api/rag-inspect" in routes
