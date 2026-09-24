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

    if provider == "gemini":
        api_key = settings.gemini_api_key
        if not api_key or api_key == "sua_chave_gemini_aqui":
            raise ValueError(
                "GEMINI_API_KEY não foi encontrada no arquivo .env!\n"
                "Obtenha uma chave gratuita em: https://aistudio.google.com/app/apikey "
                "e configure no arquivo .env."
            )
        
        from langchain_google_genai import ChatGoogleGenerativeAI
        chosen_model = model_name or settings.default_model
        return ChatGoogleGenerativeAI(
            model=chosen_model,
            google_api_key=api_key,
            temperature=target_temp,
            max_output_tokens=target_max_tokens,
        )

    elif provider == "claude" or provider == "anthropic":
        api_key = settings.anthropic_api_key
        if not api_key or api_key == "sua_chave_claude_aqui":
            raise ValueError(
                "ANTHROPIC_API_KEY não foi encontrada no arquivo .env!\n"
                "Insira sua chave no arquivo .env."
            )
        from langchain_anthropic import ChatAnthropic
        chosen_model = model_name or "claude-3-5-sonnet-20241022"
        return ChatAnthropic(
            model=chosen_model,
            anthropic_api_key=api_key,
            temperature=target_temp,
            max_tokens_to_sample=target_max_tokens,
        )

    else:
        raise ValueError(f"Provedor LLM '{provider}' não suportado. Use 'gemini' ou 'claude'.")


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

