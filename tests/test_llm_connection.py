import pytest
from src.config import settings
from src.core.llm_factory import get_llm


def test_settings_loaded():
    """Valida se as configurações e valores padrão foram carregados."""
    assert settings.llm_provider in ["gemini", "claude"]
    assert settings.default_temperature == 0.2
    assert settings.max_output_tokens == 2048


def test_get_llm_without_key_raises_informative_error():
    """Valida se uma mensagem clara é exibida quando a API Key não está configurada."""
    original_key = settings.gemini_api_key
    try:
        settings.gemini_api_key = None
        with pytest.raises(ValueError, match="GEMINI_API_KEY não foi encontrada"):
            get_llm()
    finally:
        settings.gemini_api_key = original_key


@pytest.mark.skipif(
    not settings.gemini_api_key or settings.gemini_api_key == "sua_chave_gemini_aqui",
    reason="Requer GEMINI_API_KEY configurada no arquivo .env"
)
def test_llm_invocation():
    """Testa invocação real do Gemini quando a chave estiver disponível."""
    llm = get_llm()
    try:
        response = llm.invoke("Responda apenas 'OK' em uma palavra.")
    except Exception as e:
        if "402" in str(e) or "prepayment credits" in str(e).lower():
            pytest.skip("Créditos pré-pagos esgotados na chave do Gemini (HTTP 402)")
        raise

    from src.core.llm_factory import format_message_content
    text = format_message_content(response.content)
    assert len(text.strip()) > 0
