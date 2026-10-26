"""Construção do Grafo do Agente ReAct com LangChain `create_agent` (LangGraph por baixo).

Conceito-Chave para a Certificação Oracle:
- Arquitetura ReAct (Reasoning + Acting):
  1. Thought: O modelo avalia a mensagem e decide se uma tool é necessária.
  2. Action: Dispara a tool com os argumentos estritos.
  3. Observation: Recebe o retorno da ferramenta.
  4. Response: Gera a resposta final fundamentada (Grounded).
- Orquestração = o "sistema operacional do agente": é o loop que gerencia as voltas,
  a memória curta (histórico da thread) e a máquina de estado. Sem controle, ele é o ponto
  fraco: cada volta do loop é uma chamada paga ao LLM e reenvia o histórico inteiro.
- Execução fugitiva (Aula 5, ameaça 5): um loop sem teto pode gastar sem parar. Por isso
  o loop ganha limites explícitos (`ModelCallLimitMiddleware`, `ToolCallLimitMiddleware`).
- State & Memory: Uso de Checkpointers para manter o histórico de mensagens por thread_id,
  agora com corte de histórico (`trim_history`) para custo/latência/RAM não crescerem sem limite.
"""

from typing import List, Optional, Sequence

from langchain.agents import create_agent as _lc_create_agent
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    hook_config,
    ModelFallbackMiddleware,
    ToolCallLimitMiddleware,
    before_model,
)
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, RemoveMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from src.config import settings
from src.core.llm_factory import get_llm_chain
from src.agent.prompts import build_system_prompt
from src.tools.policy_tools import consultar_politicas_internas


def _is_human(msg: AnyMessage) -> bool:
    return isinstance(msg, HumanMessage) or getattr(msg, "type", None) == "human"


def _is_tool(msg: AnyMessage) -> bool:
    return isinstance(msg, ToolMessage) or getattr(msg, "type", None) == "tool"


def compute_history_cut(messages: Sequence[AnyMessage], max_messages: int) -> int:
    """Índice do 1º item a MANTER (tudo antes dele deve ser removido). 0 = nada a cortar.

    Regras (corte simples por quantidade de mensagens, sem resumo):
    - Mantém, no máximo, as últimas `max_messages` mensagens, EXCETO se o turno atual for
      maior que isso (então preserva o turno atual inteiro: nunca perde a pergunta em curso).
    - A janela começa numa HumanMessage sempre que possível. Isso garante que nunca começa
      por um ToolMessage órfão nem separa um AIMessage(tool_calls) dos seus ToolMessages
      (os pares ficam sempre juntos dentro do mesmo turno, que começa numa HumanMessage).
    - Se o candidato não é Human, avança até a próxima HumanMessage; se não houver nenhuma
      depois dele, recua até a última HumanMessage (o turno atual).
    - Sem nenhuma HumanMessage (caso anômalo): recua o início até sair de ToolMessages,
      parando no AIMessage que originou as tools.
    """
    total = len(messages)
    if max_messages <= 0 or total <= max_messages:
        return 0

    candidate = total - max_messages
    if _is_human(messages[candidate]):
        return candidate

    for i in range(candidate + 1, total):
        if _is_human(messages[i]):
            return i

    for i in range(candidate - 1, -1, -1):
        if _is_human(messages[i]):
            return i

    # Sem HumanMessage: evita começar em ToolMessage órfão (recua até o AIMessage dono das tools)
    start = candidate
    while start > 0 and _is_tool(messages[start]):
        start -= 1
    return start


def make_history_trimmer(max_messages: int):
    """Cria o middleware `before_model` que corta o histórico de forma DESTRUTIVA.

    Decisão: destrutivo (RemoveMessage no estado do checkpointer) e não apenas na requisição
    (`wrap_model_call`). Motivo: além de reduzir tokens enviados, limita o que fica na RAM
    do `InMemorySaver` (as mensagens antigas deixam de existir no estado). O custo é perder
    contexto antigo de forma definitiva; é o tradeoff aceito (ver docs da Fase 2).
    """

    @before_model(name="HistoryTrimmer")
    def trim_history(state, runtime):  # noqa: ARG001 - assinatura exigida pelo middleware
        messages: List[AnyMessage] = state["messages"]
        cut = compute_history_cut(messages, max_messages)
        if cut <= 0:
            return None
        removals = [RemoveMessage(id=m.id) for m in messages[:cut] if getattr(m, "id", None)]
        return {"messages": removals} if removals else None

    return trim_history


LIMIT_REACHED_MESSAGE = (
    "Não consegui concluir a resposta dentro do limite de consultas por pergunta. "
    "Tente reformular de forma mais específica ou dividir em perguntas menores."
)


class FriendlyModelCallLimit(ModelCallLimitMiddleware):
    """Igual ao `ModelCallLimitMiddleware`, mas a mensagem de encerramento é amigável e em português.

    O texto padrão da biblioteca ("Model call limits exceeded: run limit (4/4)") é técnico e
    em inglês, e iria direto para o embed do Discord.
    """

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime):
        update = super().before_model(state, runtime)
        if update and update.get("jump_to") == "end":
            update = {**update, "messages": [AIMessage(content=LIMIT_REACHED_MESSAGE)]}
        return update

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state, runtime):
        return self.before_model(state, runtime)


def build_middleware(chain: Sequence) -> list:
    """Monta a pilha de middlewares do loop a partir da cadeia de modelos.

    exit_behavior escolhido (o usuário deve receber resposta útil, não exceção):
    - ModelCallLimit "end": ao estourar, o grafo termina e injeta uma AIMessage explicando
      o limite (o modelo não é chamado de novo).
    - ToolCallLimit "continue": a tool excedida devolve um ToolMessage de erro e o MODELO
      segue, respondendo com o que já coletou. Se ele insistir em tools, o limite de chamadas
      de modelo encerra o loop.
    """
    middleware: list = [make_history_trimmer(settings.agent_history_messages)]

    fallbacks = list(chain[1:])
    if fallbacks and settings.enable_llm_fallbacks:
        middleware.append(ModelFallbackMiddleware(*fallbacks))

    middleware.append(FriendlyModelCallLimit(run_limit=settings.agent_max_model_calls, exit_behavior="end"))
    middleware.append(ToolCallLimitMiddleware(run_limit=settings.agent_max_tool_calls, exit_behavior="continue"))
    return middleware


def build_agent(chain: Sequence, tools: Optional[list] = None, checkpointer=None, system_prompt: Optional[str] = None):
    """Compila o agente a partir de uma cadeia de modelos já construída (útil em testes)."""
    return _lc_create_agent(
        model=chain[0],
        tools=tools if tools is not None else [consultar_politicas_internas],
        system_prompt=system_prompt if system_prompt is not None else build_system_prompt(),
        checkpointer=checkpointer if checkpointer is not None else InMemorySaver(),
        middleware=build_middleware(chain),
    )


def create_agent(checkpointer: Optional[InMemorySaver] = None):
    """
    Cria e compila o agente equipado com as ferramentas de RAG (Políticas).
    O Jira é consultado apenas via menu interativo (/jira).
    """
    return build_agent(get_llm_chain(), checkpointer=checkpointer)
