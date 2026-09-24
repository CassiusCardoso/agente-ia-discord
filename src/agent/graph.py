"""Construção do Grafo do Agente ReAct com LangGraph.

Conceito-Chave para a Certificação Oracle:
- Arquitetura ReAct (Reasoning + Acting):
  1. Thought: O modelo avalia a mensagem e decide se uma tool é necessária.
  2. Action: Dispara a tool com os argumentos estritos.
  3. Observation: Recebe o retorno da ferramenta.
  4. Response: Gera a resposta final fundamentada (Grounded).
- State & Memory: Uso de Checkpointers para manter o histórico de mensagens por thread_id.
"""

from typing import Optional
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver
from src.core.llm_factory import get_llm
from src.agent.prompts import AGENT_SYSTEM_PROMPT
from src.tools.policy_tools import consultar_politicas_internas
from src.tools.jira_tools import consultar_status_jira


def create_agent(checkpointer: Optional[MemorySaver] = None):
    """
    Cria e compila o agente LangGraph ReAct equipado com as ferramentas
    de RAG (Políticas) e Jira.
    """
    llm = get_llm()
    tools = [consultar_politicas_internas, consultar_status_jira]
    
    # Se nenhum checkpointer for passado, instancia memória em runtime
    memory = checkpointer if checkpointer is not None else MemorySaver()

    agent_executor = create_react_agent(
        model=llm,
        tools=tools,
        prompt=AGENT_SYSTEM_PROMPT,
        checkpointer=memory
    )
    return agent_executor
