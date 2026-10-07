"""Testes da cadeia de LLMs (Fase 1): ordem, derivação, chaves ausentes, fallback e telemetria.
Nenhum teste faz chamada de rede: usa modelos falsos e monkeypatch.
"""

import logging
import sys

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from src.config import settings
from src.core import llm_factory
from src.core.cost_tracker import CostTracker
from src.core.llm_factory import (
    describe_chain,
    get_llm,
    get_llm_chain,
    provider_for_model,
    resolve_chain_names,
)
from src.core.llm_telemetry import LLMTelemetryHandler, summarize_turn_usage


@pytest.fixture
def cfg(monkeypatch):
    """Configuração limpa: todas as chaves presentes (falsas), cadeia vazia, provedor gemini."""
    values = {
        "llm_chain": "",
        "llm_provider": "gemini",
        "gemini_api_key": "AIza_dummy_key_for_tests_0000",
        "groq_api_key": "gsk_dummy_key_for_tests",
        "cerebras_api_key": "csk-dummy-key-for-tests",
        "anthropic_api_key": "sk-ant-dummy-key",
        "enable_llm_fallbacks": True,
    }
    for k, v in values.items():
        monkeypatch.setattr(settings, k, v)
    return settings


def test_order_follows_llm_chain(cfg, monkeypatch):
    monkeypatch.setattr(settings, "llm_chain", "cerebras, groq ,gemini")
    assert resolve_chain_names() == ["cerebras", "groq", "gemini"]


def test_derived_chain_puts_provider_first_and_never_anthropic(cfg, monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "groq")
    assert resolve_chain_names() == ["groq", "gemini", "cerebras"]
    # mesmo com ANTHROPIC_API_KEY válida e LLM_PROVIDER=claude, a derivação não inclui anthropic
    monkeypatch.setattr(settings, "llm_provider", "claude")
    assert "anthropic" not in resolve_chain_names()


def test_anthropic_only_when_explicit(cfg, monkeypatch):
    monkeypatch.setattr(settings, "llm_chain", "gemini,claude")
    assert resolve_chain_names() == ["gemini", "anthropic"]


def test_provider_without_key_is_skipped(cfg, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", None)
    monkeypatch.setattr(settings, "groq_api_key", "sua_chave_groq_aqui")  # placeholder
    monkeypatch.setattr(settings, "llm_chain", "gemini,groq,cerebras")
    assert resolve_chain_names() == ["cerebras"]


def test_anthropic_package_missing_is_skipped(cfg, monkeypatch):
    monkeypatch.setattr(settings, "llm_chain", "anthropic,groq")
    monkeypatch.setitem(sys.modules, "langchain_anthropic", None)  # força ImportError
    chain = get_llm_chain()
    assert len(chain) == 1


def test_no_keys_raises_informative_error(cfg, monkeypatch):
    for k in ("gemini_api_key", "groq_api_key", "cerebras_api_key", "anthropic_api_key"):
        monkeypatch.setattr(settings, k, None)
    with pytest.raises(ValueError, match="Nenhuma chave de LLM válida encontrada"):
        get_llm()


def test_models_built_with_no_retries_and_timeout(cfg, monkeypatch):
    monkeypatch.setattr(settings, "llm_chain", "gemini,groq,cerebras")
    monkeypatch.setattr(settings, "llm_timeout_s", 12.0)
    chain = get_llm_chain()
    assert len(chain) == 3
    for llm in chain:
        assert llm.max_retries == 0
        assert len(llm.callbacks) == 1 and isinstance(llm.callbacks[0], LLMTelemetryHandler)
    gemini, groq, cerebras = chain
    assert gemini.timeout == 12.0
    assert str(cerebras.openai_api_base) == "https://api.cerebras.ai/v1"


def test_get_llm_uses_with_fallbacks_and_respects_flag(cfg, monkeypatch):
    monkeypatch.setattr(settings, "llm_chain", "gemini,groq,cerebras")
    llm = get_llm()
    assert len(llm.fallbacks) == 2
    monkeypatch.setattr(settings, "enable_llm_fallbacks", False)
    assert not hasattr(get_llm(), "fallbacks")


def test_describe_chain_and_provider_for_model(cfg, monkeypatch):
    monkeypatch.setattr(settings, "llm_chain", "gemini,groq")
    monkeypatch.setattr(settings, "default_model", "gemini-3.1-flash-lite")
    monkeypatch.setattr(settings, "groq_model", "openai/gpt-oss-120b")
    assert describe_chain() == "gemini:gemini-3.1-flash-lite -> groq:openai/gpt-oss-120b"
    assert provider_for_model("gemini-3.1-flash-lite") == "gemini"
    assert provider_for_model("models/gemini-3.5-flash") == "gemini"
    assert provider_for_model("openai/gpt-oss-120b") == "groq"
    assert provider_for_model("gpt-oss-120b") == "cerebras"
    assert provider_for_model("claude-haiku-4-5") == "anthropic"
    assert provider_for_model(None) is None


class _FailingChat(GenericFakeChatModel):
    """Modelo falso cujo primário sempre falha (simula 429/saldo zerado)."""

    def _generate(self, *args, **kwargs):
        raise RuntimeError("429 saldo esgotado key=AIzaSyFAKEFAKEFAKEFAKEFAKEFAKE12345")


def test_fallback_answers_and_handler_logs_error(caplog):
    primary = _FailingChat(messages=iter([]), callbacks=[LLMTelemetryHandler("gemini", "gemini-x")])
    secondary = GenericFakeChatModel(
        messages=iter([AIMessage(content="resposta do fallback")]),
        callbacks=[LLMTelemetryHandler("groq", "openai/gpt-oss-120b")],
    )
    llm = primary.with_fallbacks([secondary])
    with caplog.at_level(logging.INFO, logger="llm.telemetry"):
        result = llm.invoke("oi")
    assert result.content == "resposta do fallback"

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert "provider=gemini" in text and "model=gemini-x" in text
    assert "RuntimeError" in text and "fallback" in text
    assert "AIzaSyFAKE" not in text  # chave mascarada
    oks = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert any("llm_ok provider=groq" in m for m in oks)


def _ai(model, i, o):
    return AIMessage(
        content="x",
        usage_metadata={"input_tokens": i, "output_tokens": o, "total_tokens": i + o},
        response_metadata={"model_name": model},
    )


def test_summarize_turn_usage_ignores_previous_turns(cfg):
    msgs = [
        HumanMessage(content="pergunta antiga"),
        _ai("gemini-3.1-flash-lite", 1000, 500),   # turno anterior: não conta
        HumanMessage(content="pergunta nova"),
        _ai("gemini-3.1-flash-lite", 100, 20),     # 1ª chamada do ReAct (tool call)
        ToolMessage(content="trechos", tool_call_id="t1"),
        _ai("openai/gpt-oss-120b", 300, 80),       # 2ª chamada, respondida pelo fallback
    ]
    turn = summarize_turn_usage(msgs)
    assert turn["input_tokens"] == 400
    assert turn["output_tokens"] == 100
    assert turn["total_tokens"] == 500
    assert turn["llm_calls"] == 2
    assert turn["models"] == ["gemini-3.1-flash-lite", "openai/gpt-oss-120b"]
    assert turn["provider"] == "groq"  # provedor real = quem deu a última resposta
    assert turn["by_model"]["gemini-3.1-flash-lite"] == {"input_tokens": 100, "output_tokens": 20}


def test_summarize_turn_usage_without_usage_returns_zero():
    turn = summarize_turn_usage([HumanMessage(content="oi"), AIMessage(content="olá")])
    assert turn["total_tokens"] == 0 and turn["provider"] is None and turn["models"] == []


def test_cost_per_model_from_turn(cfg):
    msgs = [
        HumanMessage(content="q"),
        _ai("gemini-3.1-flash-lite", 1_000_000, 0),
        _ai("openai/gpt-oss-120b", 0, 1_000_000),
    ]
    turn = summarize_turn_usage(msgs)
    tracker = CostTracker()
    total = sum(
        tracker.track_usage(u["input_tokens"], u["output_tokens"], model_name=m)["request_cost_usd"]
        for m, u in turn["by_model"].items()
    )
    assert round(total, 4) == round(0.25 + 0.60, 4)


def test_metrics_counts_new_providers():
    from src.core.metrics import MetricsCollector
    c = MetricsCollector()
    c.record_message(10.0, provider="cerebras", prompt_tokens=5, completion_tokens=5)
    c.record_message(10.0, provider="claude", prompt_tokens=5, completion_tokens=5)
    m = c.get_metrics()
    assert m["providers"]["cerebras"]["requests"] == 1
    assert m["providers"]["anthropic"]["requests"] == 1
    assert m["provider_distribution"]["groq_requests"] == 0
