import pytest
from src.config import settings
from src.tools.jira_tools import consultar_status_jira
from src.tools.policy_tools import consultar_politicas_internas
from src.agent.graph import create_agent


def test_tools_direct_execution():
    """Valida a execução unitária direta das ferramentas."""
    # Teste da ferramenta Jira
    jira_res = consultar_status_jira.invoke({"chave_ou_projeto": "LORENA-101"})
    assert "Em Progresso" in jira_res
    assert "LORENA-101" in jira_res

    # Teste de issue inexistente
    jira_not_found = consultar_status_jira.invoke({"chave_ou_projeto": "NAO-EXISTE-999"})
    assert "Nenhuma tarefa encontrada" in jira_not_found


def test_agent_initialization():
    """Valida a instanciação do grafo do agente."""
    if not settings.gemini_api_key or settings.gemini_api_key == "sua_chave_gemini_aqui":
        pytest.skip("Requer GEMINI_API_KEY configurada para instanciar o modelo do agente")
    
    agent = create_agent()
    assert agent is not None


@pytest.mark.skipif(
    not settings.gemini_api_key or settings.gemini_api_key == "sua_chave_gemini_aqui",
    reason="Requer GEMINI_API_KEY configurada no arquivo .env"
)
def test_agent_react_invocation():
    """Valida o ciclo completo ReAct com Tool Calling e memória de thread."""
    agent = create_agent()
    config = {"configurable": {"thread_id": "test_thread_01"}}

    # Pergunta que deve acionar a ferramenta do Jira
    try:
        response = agent.invoke(
            {"messages": [("user", "Qual é o status da tarefa LORENA-101 no Jira?")]},
            config=config
        )
    except Exception as e:
        if "402" in str(e) or "prepayment credits" in str(e).lower():
            pytest.skip("Créditos pré-pagos esgotados na chave do Gemini (HTTP 402)")
        raise

    from src.core.llm_factory import format_message_content
    last_message = format_message_content(response["messages"][-1].content)
    assert "LORENA-101" in last_message or "Progresso" in last_message
