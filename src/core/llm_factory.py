"""Fábrica de LLMs com cadeia de provedores (cérebro do agente).

Conceito-Chave para a Certificação Oracle:
- LLM = cérebro do agente; resiliência e observabilidade:
  a cadeia define quem responde primeiro e quem assume se o primário falhar
  (chave inválida, modelo 404, saldo zerado, timeout). Cada modelo recebe um callback
  de telemetria, então a troca de provedor deixa de ser silenciosa.
- Só entram provedores que não treinam com dados do cliente.
"""

import logging
from typing import Callable, Dict, List, Optional

from langchain_core.language_models.chat_models import BaseChatModel

from src.config import settings
from src.core.llm_telemetry import LLMTelemetryHandler

logger = logging.getLogger(__name__)

CEREBRAS_BASE_URL = "https://api.cerebras.ai/v1"


def _model_for(provider: str) -> str:
    """Nome do modelo configurado para o provedor."""
    return {
        "gemini": settings.default_model,
        "groq": settings.groq_model,
        "cerebras": settings.cerebras_model,
        "anthropic": settings.anthropic_model,
    }[provider]


def _build_gemini(model: str, temperature: float, max_tokens: int, callbacks: list) -> BaseChatModel:
    from langchain_google_genai import ChatGoogleGenerativeAI
    return ChatGoogleGenerativeAI(
        model=model,
        google_api_key=settings.gemini_api_key,
        temperature=temperature,
        max_output_tokens=max_tokens,
        max_retries=0,
        timeout=settings.llm_timeout_s,
        callbacks=callbacks,
    )


def _build_groq(model: str, temperature: float, max_tokens: int, callbacks: list) -> BaseChatModel:
    from langchain_groq import ChatGroq
    return ChatGroq(
        model=model,
        groq_api_key=settings.groq_api_key,
        temperature=temperature,
        max_tokens=max_tokens,
        max_retries=0,
        timeout=settings.llm_timeout_s,
        callbacks=callbacks,
    )


def _build_cerebras(model: str, temperature: float, max_tokens: int, callbacks: list) -> BaseChatModel:
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(
        model=model,
        api_key=settings.cerebras_api_key,
        base_url=CEREBRAS_BASE_URL,
        temperature=temperature,
        max_tokens=max_tokens,
        max_retries=0,
        timeout=settings.llm_timeout_s,
        callbacks=callbacks,
    )


def _build_anthropic(model: str, temperature: float, max_tokens: int, callbacks: list) -> BaseChatModel:
    # Import tardio: o pacote é opcional (ImportError é tratado em get_llm_chain)
    from langchain_anthropic import ChatAnthropic
    return ChatAnthropic(
        model=model,
        api_key=settings.anthropic_api_key,
        temperature=temperature,
        max_tokens=max_tokens,
        max_retries=0,
        timeout=settings.llm_timeout_s,
        callbacks=callbacks,
    )


# Registro de provedores: nome -> construtor
_BUILDERS: Dict[str, Callable[..., BaseChatModel]] = {
    "gemini": _build_gemini,
    "groq": _build_groq,
    "cerebras": _build_cerebras,
    "anthropic": _build_anthropic,
}


def resolve_chain_names() -> List[str]:
    """Nomes dos provedores da cadeia (LLM_CHAIN ou derivada do LLM_PROVIDER), sem os que não têm chave."""
    names = []
    for name in settings.resolved_llm_chain():
        if name not in _BUILDERS:
            logger.warning("Provedor desconhecido '%s' na cadeia de LLM; ignorado.", name)
            continue
        if not settings.has_provider_key(name):
            logger.warning("Provedor '%s' ignorado: chave de API ausente ou placeholder.", name)
            continue
        names.append(name)
    return names


def get_llm_chain(
    model_name: Optional[str] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
) -> List[BaseChatModel]:
    """Constrói a lista ordenada de modelos (primário primeiro). Pula provedores sem chave/pacote.

    `model_name`, se informado, sobrescreve o modelo do primeiro provedor da cadeia.
    """
    temp = temperature if temperature is not None else settings.default_temperature
    max_tok = max_tokens if max_tokens is not None else settings.max_output_tokens

    chain: List[BaseChatModel] = []
    for idx, name in enumerate(resolve_chain_names()):
        model = model_name if (model_name and idx == 0) else _model_for(name)
        handler = LLMTelemetryHandler(provider=name, model=model)
        try:
            chain.append(_BUILDERS[name](model, temp, max_tok, [handler]))
        except ImportError as e:
            logger.warning("Provedor '%s' ignorado: pacote não instalado (%s).", name, e)

    if not chain:
        raise ValueError(
            "Nenhuma chave de LLM válida encontrada! "
            "Configure GEMINI_API_KEY, GROQ_API_KEY ou CEREBRAS_API_KEY no arquivo .env ou no Render "
            "(e confira o LLM_CHAIN)."
        )
    return chain


def describe_chain() -> str:
    """Texto legível da cadeia ativa, ex.: 'gemini:gemini-3.1-flash-lite -> groq:openai/gpt-oss-120b'."""
    names = resolve_chain_names()
    if not names:
        return "(nenhum provedor com chave configurada)"
    return " -> ".join(f"{n}:{_model_for(n)}" for n in names)


def provider_for_model(model_name: Optional[str]) -> Optional[str]:
    """Descobre o provedor a partir do nome do modelo que respondeu (response_metadata)."""
    if not model_name:
        return None
    m = model_name.strip().lower()
    if m.startswith("models/"):
        m = m[len("models/"):]
    # 1) coincidência exata com os modelos configurados
    for prov in ("groq", "cerebras", "anthropic", "gemini"):
        if _model_for(prov).lower() == m:
            return prov
    # 2) heurística pelo nome
    if "gemini" in m:
        return "gemini"
    if "claude" in m:
        return "anthropic"
    if "/" in m:  # ids da Groq têm prefixo de organização (openai/..., meta-llama/...)
        return "groq"
    if "gpt-oss" in m or "llama" in m:
        return "cerebras"
    return None


def get_llm(
    model_name: Optional[str] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
) -> BaseChatModel:
    """Modelo pronto para uso: primário com fallbacks automáticos (ou só o primário se desativado).

    Mantido para compatibilidade; a Fase 2 trocará `with_fallbacks` por middleware do `create_agent`.
    """
    chain = get_llm_chain(model_name=model_name, temperature=temperature, max_tokens=max_tokens)
    if len(chain) == 1 or not settings.enable_llm_fallbacks:
        return chain[0]
    return chain[0].with_fallbacks(chain[1:])


def format_message_content(content) -> str:
    """Extrai texto limpo de conteúdos que podem ser str ou lista de blocos/dicionários."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and "text" in item:
                parts.append(item["text"])
            elif hasattr(item, "text"):
                parts.append(getattr(item, "text"))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)
