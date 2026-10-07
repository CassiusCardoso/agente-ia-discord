"""Testes da Fase 2 (loop e memória sob controle). Sem rede: modelos falsos e monkeypatch."""

import asyncio
from typing import Any, List

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from src.agent.graph import build_agent, build_middleware, compute_history_cut
from src.agent.memory import ThreadExpiry
from src.agent.runtime import AgentTimeoutError, invoke_with_timeout
from src.config import settings
from src.core.llm_telemetry import summarize_turn_usage


# ---------------------------------------------------------------- fakes

class ToolCapableFake(GenericFakeChatModel):
    """Fake que aceita bind_tools (o create_agent precisa disso)."""

    def bind_tools(self, tools, **kwargs):
        return self


class FailingModel(ToolCapableFake):
    """Primário que sempre falha (como um 429/402 do provedor)."""

    def _generate(self, *args, **kwargs):
        raise RuntimeError("429 quota exceeded")

    async def _agenerate(self, *args, **kwargs):
        raise RuntimeError("429 quota exceeded")


class LoopingModel(ToolCapableFake):
    """Modelo que pede a tool em TODA volta, para sempre (simula execução fugitiva)."""

    calls: int = 0

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        from langchain_core.outputs import ChatGeneration, ChatResult

        self.calls += 1
        msg = AIMessage(
            content="",
            tool_calls=[{"name": "busca", "args": {"q": "x"}, "id": f"call_{self.calls}"}],
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])


def fake(*texts: str) -> ToolCapableFake:
    return ToolCapableFake(messages=iter([AIMessage(content=t) for t in texts]))


@tool
def busca(q: str) -> str:
    """Busca de teste."""
    return f"resultado para {q}"


def ask(agent, text: str, thread: str = "t1") -> dict:
    return agent.invoke({"messages": [("user", text)]}, config={"configurable": {"thread_id": thread}})


@pytest.fixture
def cfg(monkeypatch):
    monkeypatch.setattr(settings, "enable_llm_fallbacks", True)
    monkeypatch.setattr(settings, "agent_max_model_calls", 4)
    monkeypatch.setattr(settings, "agent_max_tool_calls", 3)
    monkeypatch.setattr(settings, "agent_history_messages", 8)
    return settings


# ---------------------------------------------------------------- fallback

def test_fallback_via_middleware(cfg):
    """Primário lança erro; o ModelFallbackMiddleware entrega a chamada ao secundário."""
    agent = build_agent([FailingModel(messages=iter([])), fake("resposta do secundário")], tools=[busca])
    result = ask(agent, "olá")
    assert result["messages"][-1].content == "resposta do secundário"


def test_fallback_desligado_nao_adiciona_middleware(cfg, monkeypatch):
    monkeypatch.setattr(settings, "enable_llm_fallbacks", False)
    nomes = [type(m).__name__ for m in build_middleware([fake("a"), fake("b")])]
    assert "ModelFallbackMiddleware" not in nomes


def test_sem_fallbacks_na_cadeia_nao_adiciona_middleware(cfg):
    nomes = [type(m).__name__ for m in build_middleware([fake("a")])]
    assert "ModelFallbackMiddleware" not in nomes
    assert "FriendlyModelCallLimit" in nomes and "ToolCallLimitMiddleware" in nomes


# ---------------------------------------------------------------- limites do loop

def test_limite_de_chamadas_encerra_loop_infinito_sem_excecao(cfg, monkeypatch):
    monkeypatch.setattr(settings, "agent_max_model_calls", 3)
    monkeypatch.setattr(settings, "agent_max_tool_calls", 2)
    model = LoopingModel(messages=iter([]))
    agent = build_agent([model], tools=[busca])

    result = ask(agent, "pergunta que nunca termina")  # não pode lançar exceção

    last = result["messages"][-1]
    assert isinstance(last, AIMessage) and last.content.strip()  # usuário recebe um texto
    assert not last.tool_calls
    assert "limite" in last.content  # mensagem amigável em português, não o texto cru da biblioteca
    assert model.calls <= 3  # o teto de chamadas pagas foi respeitado
    # a 3ª tool call excedeu o teto de tools: virou ToolMessage de erro, sem executar a busca
    tool_msgs = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert len([m for m in tool_msgs if "resultado para" in str(m.content)]) <= 2


# ---------------------------------------------------------------- corte de histórico

def H(t, i):
    return HumanMessage(content=t, id=f"h{i}")


def A(t, i, calls=None):
    return AIMessage(content=t, id=f"a{i}", tool_calls=calls or [])


def T(i, call_id):
    return ToolMessage(content="r", tool_call_id=call_id, id=f"t{i}")


def _valida_janela(msgs: List[Any]):
    assert not isinstance(msgs[0], ToolMessage), "começou por ToolMessage órfão"
    pendentes = set()
    for m in msgs:
        if isinstance(m, AIMessage):
            assert not pendentes, "AIMessage com tool_calls sem todos os ToolMessages"
            pendentes = {c["id"] for c in m.tool_calls}
        elif isinstance(m, ToolMessage):
            assert m.tool_call_id in pendentes, "ToolMessage sem a AIMessage correspondente"
            pendentes.discard(m.tool_call_id)


def test_corte_nao_corta_quando_cabe():
    msgs = [H("1", 1), A("a", 1), H("2", 2)]
    assert compute_history_cut(msgs, 8) == 0


def test_corte_comeca_em_humana_e_preserva_pares():
    call = [{"name": "busca", "args": {}, "id": "c1"}]
    msgs = [
        H("p1", 1), A("", 1, call), T(1, "c1"), A("r1", 2),
        H("p2", 2), A("", 3, [{"name": "busca", "args": {}, "id": "c2"}]), T(2, "c2"), A("r2", 4),
        H("p3", 3),
    ]
    # candidato (9-8=1) cai em AIMessage(tool_calls): avança para a próxima Human (índice 4)
    cut = compute_history_cut(msgs, 8)
    assert cut == 4
    janela = msgs[cut:]
    assert len(janela) <= 8
    assert isinstance(janela[0], HumanMessage)
    _valida_janela(janela)


def test_corte_candidato_em_toolmessage_nao_deixa_orfao():
    call = [{"name": "busca", "args": {}, "id": "c1"}]
    msgs = [H("p1", 1), A("", 1, call), T(1, "c1"), A("r1", 2), H("p2", 2), A("r2", 3)]
    cut = compute_history_cut(msgs, 4)  # candidato = índice 2 (ToolMessage)
    janela = msgs[cut:]
    assert isinstance(janela[0], HumanMessage)
    _valida_janela(janela)


def test_corte_turno_atual_maior_que_janela_e_preservado():
    c = lambda n: [{"name": "busca", "args": {}, "id": f"c{n}"}]
    msgs = [H("antigo", 1), A("r", 1), H("atual", 2), A("", 2, c(1)), T(1, "c1"), A("", 3, c(2)), T(2, "c2")]
    cut = compute_history_cut(msgs, 3)  # janela de 3 não comporta o turno atual (5 msgs)
    assert cut == 2  # recua até a Human do turno atual
    _valida_janela(msgs[cut:])


def test_corte_destrutivo_no_estado_e_resumo_de_uso_correto(cfg, monkeypatch):
    """Após vários turnos o estado guarda no máximo ~N mensagens e o uso do turno continua correto."""
    monkeypatch.setattr(settings, "agent_history_messages", 4)
    respostas = [AIMessage(content=f"r{i}", usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
                 for i in range(6)]
    model = ToolCapableFake(messages=iter(respostas))
    saver = InMemorySaver()
    agent = build_agent([model], tools=[busca], checkpointer=saver)

    for i in range(6):
        result = ask(agent, f"pergunta {i}")

    state = agent.get_state({"configurable": {"thread_id": "t1"}}).values["messages"]
    assert len(state) <= 4
    assert isinstance(state[0], HumanMessage)
    assert state[-1].content == "r5" and state[-2].content == "pergunta 5"

    turn = summarize_turn_usage(result["messages"])
    assert turn["input_tokens"] == 10 and turn["output_tokens"] == 5 and turn["llm_calls"] == 1


# ---------------------------------------------------------------- expiração de threads

class Relogio:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _saver_com_threads(*ids):
    saver = InMemorySaver()
    agent = build_agent([ToolCapableFake(messages=iter([AIMessage(content="ok")] * len(ids)))], tools=[busca], checkpointer=saver)
    for i in ids:
        ask(agent, "oi", thread=i)
    return saver, agent


def _tem(agent, thread):
    return bool(agent.get_state({"configurable": {"thread_id": thread}}).values)


def test_expiracao_remove_so_threads_inativas():
    saver, agent = _saver_com_threads("velha", "nova")
    relogio = Relogio()
    exp = ThreadExpiry(saver, ttl_hours=1, sweep_interval_s=0, clock=relogio)
    exp.touch("velha")
    relogio.t += 2 * 3600
    exp.touch("nova")  # usada agora

    removidas = exp.sweep()

    assert removidas == ["velha"]
    assert not _tem(agent, "velha")
    assert _tem(agent, "nova")
    assert len(exp) == 1


def test_expiracao_respeita_intervalo_entre_varreduras():
    saver, agent = _saver_com_threads("a")
    relogio = Relogio()
    exp = ThreadExpiry(saver, ttl_hours=1, sweep_interval_s=600, clock=relogio)
    exp.touch("a")
    relogio.t += 2 * 3600 - 1000  # a ainda não venceu... mas ajuste abaixo
    relogio.t += 1000
    assert exp.maybe_sweep() == ["a"]  # passou o intervalo e o TTL
    exp.touch("b")
    relogio.t += 10  # menos que o intervalo
    assert exp.maybe_sweep() == []


def test_forget_apaga_thread():
    saver, agent = _saver_com_threads("x")
    exp = ThreadExpiry(saver, ttl_hours=1)
    exp.touch("x")
    exp.forget("x")
    assert not _tem(agent, "x") and len(exp) == 0


# ---------------------------------------------------------------- timeout

class LentoAgent:
    async def ainvoke(self, payload, config=None):
        await asyncio.sleep(5)
        return {"messages": []}


class RapidoAgent:
    async def ainvoke(self, payload, config=None):
        return {"messages": ["ok"]}


def test_timeout_levanta_agent_timeout_error():
    with pytest.raises(AgentTimeoutError):
        asyncio.run(invoke_with_timeout(LentoAgent(), {}, {}, 0.05))


def test_agente_so_tem_a_tool_de_politicas(cfg):
    """Versão sem chave de test_agent_has_no_jira_tool: estrutura do create_agent (nó 'tools')."""
    agent = build_agent([fake("x")])
    nomes = list(agent.nodes["tools"].bound.tools_by_name)
    assert nomes == ["consultar_politicas_internas"]


def test_sem_timeout_devolve_resposta():
    out = asyncio.run(invoke_with_timeout(RapidoAgent(), {}, {}, 1.0))
    assert out == {"messages": ["ok"]}
