import pytest
from src.config import settings
from src.tools.policy_tools import consultar_politicas_internas
from src.agent.graph import create_agent

_NO_KEY = not settings.gemini_api_key or settings.gemini_api_key == "sua_chave_gemini_aqui"


def test_tools_direct_execution():
    """Valida que a ferramenta de políticas está registrada como tool invocável."""
    assert consultar_politicas_internas.name == "consultar_politicas_internas"


def test_agent_initialization():
    """Valida a instanciação do grafo do agente."""
    if _NO_KEY:
        pytest.skip("Requer GEMINI_API_KEY configurada para instanciar o modelo do agente")

    agent = create_agent()
    assert agent is not None


def test_agent_has_no_jira_tool():
    """A LLM não consulta o Jira (feito via menu /jira): nenhuma tool de Jira no grafo."""
    if _NO_KEY:
        pytest.skip("Requer GEMINI_API_KEY configurada para instanciar o modelo do agente")

    agent = create_agent()
    # create_agent: o nó "tools" é um ToolNode com as tools registradas
    tool_names = list(agent.nodes["tools"].bound.tools_by_name)
    assert tool_names == ["consultar_politicas_internas"]
    assert not any("jira" in n.lower() for n in tool_names)


def test_prompt_orienta_comando_jira():
    from src.agent.prompts import AGENT_SYSTEM_PROMPT
    assert "consultar_status_jira" not in AGENT_SYSTEM_PROMPT
    assert "/jira" in AGENT_SYSTEM_PROMPT


@pytest.mark.skipif(_NO_KEY, reason="Requer GEMINI_API_KEY configurada no arquivo .env")
def test_agent_react_invocation():
    """Valida o ciclo completo ReAct com Tool Calling (RAG) e memória de thread."""
    agent = create_agent()
    config = {"configurable": {"thread_id": "test_thread_01"}}

    try:
        response = agent.invoke(
            {"messages": [("user", "Quantos dias posso fazer de home office?")]},
            config=config
        )
    except Exception as e:
        if "402" in str(e) or "prepayment credits" in str(e).lower():
            pytest.skip("Créditos pré-pagos esgotados na chave do Gemini (HTTP 402)")
        raise

    from src.core.llm_factory import format_message_content
    last_message = format_message_content(response["messages"][-1].content)
    assert last_message.strip()
