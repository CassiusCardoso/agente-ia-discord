from typing import Optional
from langchain_core.language_models.chat_models import BaseChatModel
from src.config import settings


def get_llm(
    model_name: Optional[str] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
) -> BaseChatModel:
    """
    Fábrica de modelos de linguagem (LLM Factory).
    Permite alternar entre Google Gemini, Anthropic Claude ou outros provedores
    sem alterar a lógica do agente.
    """
    provider = settings.llm_provider.lower().strip()
    target_temp = temperature if temperature is not None else settings.default_temperature
    target_max_tokens = max_tokens if max_tokens is not None else settings.max_output_tokens

    models_chain = []

    # Se provedor selecionado for Groq ou se houver chave Groq configurada
    has_groq = bool(settings.groq_api_key and settings.groq_api_key != "sua_chave_groq_aqui")
    has_gemini = bool(settings.gemini_api_key and settings.gemini_api_key != "sua_chave_gemini_aqui")

    if provider == "claude" or provider == "anthropic":
        api_key = settings.anthropic_api_key
        if not api_key or api_key == "sua_chave_claude_aqui":
            raise ValueError("ANTHROPIC_API_KEY não foi encontrada no arquivo .env!")
        from langchain_anthropic import ChatAnthropic
        chosen_model = model_name or "claude-3-5-sonnet-20241022"
        return ChatAnthropic(
            model=chosen_model,
            anthropic_api_key=api_key,
            temperature=target_temp,
            max_tokens_to_sample=target_max_tokens,
        )

    # 1. Instancia Groq (Llama 3.3 70B Open Source)
    groq_llm = None
    if has_groq:
        from langchain_groq import ChatGroq
        groq_model_name = model_name if provider == "groq" and model_name else settings.groq_model
        groq_llm = ChatGroq(
            model=groq_model_name,
            groq_api_key=settings.groq_api_key,
            temperature=target_temp,
            max_tokens=target_max_tokens,
        )

    # 2. Instancia Google Gemini
    gemini_llm = None
    if has_gemini:
        from langchain_google_genai import ChatGoogleGenerativeAI
        gemini_model_name = model_name if provider == "gemini" and model_name else settings.default_model
        gemini_llm = ChatGoogleGenerativeAI(
            model=gemini_model_name,
            google_api_key=settings.gemini_api_key,
            temperature=target_temp,
            max_output_tokens=target_max_tokens,
        )

    # Organiza a ordem de prioridade conforme provider
    if provider == "groq":
        if groq_llm:
            models_chain.append(groq_llm)
        if gemini_llm:
            models_chain.append(gemini_llm)
    elif provider == "gemini":
        if gemini_llm:
            models_chain.append(gemini_llm)
        if groq_llm:
            models_chain.append(groq_llm)
    else:
        # Fallback de autodetecção
        if groq_llm:
            models_chain.append(groq_llm)
        if gemini_llm:
            models_chain.append(gemini_llm)

    if not models_chain:
        raise ValueError(
            "Nenhuma chave de LLM válida encontrada! "
            "Configure GROQ_API_KEY ou GEMINI_API_KEY no arquivo .env ou no Render."
        )

    # Se apenas um modelo estiver disponível ou fallbacks desativados
    if len(models_chain) == 1 or not settings.enable_llm_fallbacks:
        return models_chain[0]

    # Arquitetura Resiliente: Primário com fallbacks automáticos
    primary = models_chain[0]
    fallbacks = models_chain[1:]
    return primary.with_fallbacks(fallbacks)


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

