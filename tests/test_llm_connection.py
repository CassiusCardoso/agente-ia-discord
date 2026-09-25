import pytest
from src.config import settings
from src.core.llm_factory import get_llm


def test_settings_loaded():
    """Valida se as configurações e valores padrão foram carregados."""
    assert settings.llm_provider in ["groq", "gemini", "claude"]
    assert settings.default_temperature == 0.2
    assert settings.max_output_tokens == 2048
    assert settings.enable_llm_fallbacks is True


def test_get_llm_without_keys_raises_informative_error():
    """Valida se uma mensagem clara é exibida quando nenhuma API Key está configurada."""
    orig_gemini = settings.gemini_api_key
    orig_groq = settings.groq_api_key
    try:
        settings.gemini_api_key = None
        settings.groq_api_key = None
        with pytest.raises(ValueError, match="Nenhuma chave de LLM válida encontrada"):
            get_llm()
    finally:
        settings.gemini_api_key = orig_gemini
        settings.groq_api_key = orig_groq


def test_resilient_fallback_chain_construction():
    """Valida se a cadeia de fallback é construída corretamente quando múltiplos provedores estão presentes."""
    orig_gemini = settings.gemini_api_key
    orig_groq = settings.groq_api_key
    orig_provider = settings.llm_provider
    try:
        settings.gemini_api_key = "AQ_dummy_test_key"
        settings.groq_api_key = "gsk_dummy_test_key"
        settings.llm_provider = "groq"
        settings.enable_llm_fallbacks = True

        llm = get_llm()
        assert hasattr(llm, "fallbacks")
        assert len(llm.fallbacks) == 1
    finally:
        settings.gemini_api_key = orig_gemini
        settings.groq_api_key = orig_groq
        settings.llm_provider = orig_provider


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
