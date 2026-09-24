import pytest
from src.core.cost_tracker import CostTracker, MODEL_PRICING
from src.bot.web_server import create_web_app


@pytest.fixture
def tracker():
    return CostTracker()


def test_cost_calculation(tracker):
    # 1.000.000 tokens de entrada no gemini-3.1-flash-lite = $0.075
    # 1.000.000 tokens de saída no gemini-3.1-flash-lite = $0.30
    res = tracker.track_usage(
        prompt_tokens=1_000_000,
        candidates_tokens=1_000_000,
        model_name="gemini-3.1-flash-lite"
    )
    assert res["prompt_tokens"] == 1_000_000
    assert res["candidates_tokens"] == 1_000_000
    assert res["total_tokens"] == 2_000_000
    assert round(res["request_cost_usd"], 4) == 0.3750
    assert res["request_cost_brl"] > 0


def test_cost_accumulation(tracker):
    tracker.track_usage(100, 50, model_name="gemini-3.1-flash-lite")
    tracker.track_usage(200, 100, model_name="gemini-3.1-flash-lite")

    summary = tracker.get_summary()
    assert summary["total_requests"] == 2
    assert summary["total_prompt_tokens"] == 300
    assert summary["total_candidates_tokens"] == 150
    assert summary["total_tokens"] == 450
    assert summary["total_cost_usd"] > 0


def test_discord_summary_formatting(tracker):
    tracker.track_usage(500, 200, model_name="gemini-3.1-flash-lite")
    text = tracker.format_discord_summary()
    assert "Relatório Financeiro" in text
    assert "Tokens de Entrada" in text
    assert "Custo Acumulado" in text


def test_web_server_handlers():
    import json
    import asyncio
    from aiohttp.test_utils import make_mocked_request
    from src.bot.web_server import handle_health, handle_root

    async def _run_tests():
        req = make_mocked_request("GET", "/health")
        resp = await handle_health(req)
        assert resp.status == 200
        data = json.loads(resp.text)
        assert data["status"] == "healthy"
        assert data["service"] == "agente-discord"

        req_root = make_mocked_request("GET", "/")
        resp_root = await handle_root(req_root)
        assert resp_root.status == 200
        data_root = json.loads(resp_root.text)
        assert data_root["status"] == "online"
        assert "finops_summary" in data_root

    asyncio.run(_run_tests())
