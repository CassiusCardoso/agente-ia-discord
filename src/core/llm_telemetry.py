"""Observabilidade por chamada de LLM (Fase 1 do plano de robustez).

Conceito-Chave para a Certificação Oracle:
- Observabilidade (Camada 5 da defesa em profundidade):
  não se protege nem se otimiza o que não se enxerga. Cada chamada ao "cérebro" (LLM)
  deixa um rastro estruturado: provedor, modelo, tokens e latência. Quando um provedor
  falha e o fallback assume, o motivo aparece no log (WARNING) em vez de ficar silencioso.

Duas peças:
1. `LLMTelemetryHandler`: callback anexado a cada modelo da cadeia. Loga o sucesso
   (logger `llm.telemetry`) ou a falha, deixando claro que haverá fallback.
2. `summarize_turn_usage`: soma o uso de TODAS as chamadas de um turno do agente
   (o loop ReAct pode chamar o modelo mais de uma vez por pergunta).
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import LLMResult

from src.core.security import mask_secrets

logger = logging.getLogger("llm.telemetry")


def short_error_reason(error: BaseException, max_len: int = 200) -> str:
    """Resumo curto e seguro do erro: `TipoDoErro: mensagem` (sem segredos, sem quebras de linha)."""
    msg = " ".join(str(error).split())
    msg = mask_secrets(msg)
    if len(msg) > max_len:
        msg = msg[: max_len - 3] + "..."
    return f"{type(error).__name__}: {msg}" if msg else type(error).__name__


def _extract_usage(response: LLMResult) -> Dict[str, int]:
    """Lê tokens de entrada/saída do resultado (usage_metadata ou llm_output)."""
    try:
        msg = getattr(response.generations[0][0], "message", None)
        usage = getattr(msg, "usage_metadata", None) or {}
        if usage:
            return {
                "input": int(usage.get("input_tokens", 0) or 0),
                "output": int(usage.get("output_tokens", 0) or 0),
            }
    except (IndexError, AttributeError):
        pass
    token_usage = (response.llm_output or {}).get("token_usage") or {}
    return {
        "input": int(token_usage.get("prompt_tokens", 0) or 0),
        "output": int(token_usage.get("completion_tokens", 0) or 0),
    }


class LLMTelemetryHandler(BaseCallbackHandler):
    """Callback por modelo: loga sucesso (tokens + latência) ou falha (motivo + aviso de fallback)."""

    raise_error = False  # telemetria nunca pode derrubar a chamada ao LLM

    def __init__(self, provider: str, model: str):
        self.provider = provider
        self.model = model
        self._starts: Dict[UUID, float] = {}

    def on_chat_model_start(
        self, serialized: Dict[str, Any], messages: List[List[BaseMessage]], *, run_id: UUID, **kwargs: Any
    ) -> None:
        self._starts[run_id] = time.perf_counter()

    def on_llm_start(self, serialized: Dict[str, Any], prompts: List[str], *, run_id: UUID, **kwargs: Any) -> None:
        self._starts[run_id] = time.perf_counter()

    def _latency_ms(self, run_id: UUID) -> float:
        start = self._starts.pop(run_id, None)
        return (time.perf_counter() - start) * 1000 if start is not None else -1.0

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        latency = self._latency_ms(run_id)
        usage = _extract_usage(response)
        logger.info(
            "llm_ok provider=%s model=%s tokens_in=%d tokens_out=%d latency_ms=%.0f",
            self.provider, self.model, usage["input"], usage["output"], latency,
        )

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        latency = self._latency_ms(run_id)
        logger.warning(
            'llm_error provider=%s model=%s latency_ms=%.0f reason="%s" '
            "-> se houver provedor seguinte na cadeia, o fallback assume a chamada",
            self.provider, self.model, latency, short_error_reason(error),
        )


# ---------------------------------------------------------------------------
# Uso por turno
# ---------------------------------------------------------------------------

def _model_of(msg: AIMessage) -> Optional[str]:
    meta = getattr(msg, "response_metadata", None) or {}
    return meta.get("model_name") or meta.get("model")


def summarize_turn_usage(messages: List[BaseMessage]) -> Dict[str, Any]:
    """Soma o uso de todas as AIMessages do turno atual (após a última HumanMessage).

    O checkpointer devolve o histórico inteiro da thread; só o que vem depois da última
    HumanMessage pertence ao turno em andamento. Retorna:
      - input_tokens / output_tokens / total_tokens
      - llm_calls: quantidade de AIMessages com uso/modelo registrado
      - models: modelos distintos, na ordem em que responderam
      - by_model: {modelo: {"input_tokens", "output_tokens"}} (para custo por modelo)
      - provider: provedor de quem deu a ÚLTIMA resposta (o provedor real), ou None
    """
    from src.core.llm_factory import provider_for_model  # import tardio evita ciclo

    start = 0
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], HumanMessage) or getattr(messages[i], "type", None) == "human":
            start = i + 1
            break

    in_tokens = out_tokens = calls = 0
    models: List[str] = []
    by_model: Dict[str, Dict[str, int]] = {}

    for msg in messages[start:]:
        if not isinstance(msg, AIMessage):
            continue
        usage = getattr(msg, "usage_metadata", None) or {}
        model = _model_of(msg)
        if not usage and not model:
            continue
        calls += 1
        i_tok = int(usage.get("input_tokens", 0) or usage.get("prompt_token_count", 0) or 0)
        o_tok = int(usage.get("output_tokens", 0) or usage.get("candidates_token_count", 0) or 0)
        in_tokens += i_tok
        out_tokens += o_tok
        if model and model not in models:
            models.append(model)
        bucket = by_model.setdefault(model or "unknown", {"input_tokens": 0, "output_tokens": 0})
        bucket["input_tokens"] += i_tok
        bucket["output_tokens"] += o_tok

    provider = provider_for_model(models[-1]) if models else None
    return {
        "input_tokens": in_tokens,
        "output_tokens": out_tokens,
        "total_tokens": in_tokens + out_tokens,
        "llm_calls": calls,
        "models": models,
        "by_model": by_model,
        "provider": provider,
    }
