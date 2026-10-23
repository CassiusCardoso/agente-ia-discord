"""Execução do agente com prazo máximo (Fase 2).

Conceito-Chave para a Certificação Oracle:
- Execução fugitiva (Aula 5, ameaça 5) tem duas faces: custo (limite de chamadas, no
  `graph.py`) e tempo. Este módulo cuida do tempo: se o provedor travar, o usuário não
  fica vendo "digitando..." para sempre.
"""

import asyncio
from typing import Any, Dict


class AgentTimeoutError(Exception):
    """A pergunta inteira (todas as voltas do loop) excedeu o prazo `AGENT_TIMEOUT_S`."""


async def invoke_with_timeout(agent, payload: Dict[str, Any], config: Dict[str, Any], timeout_s: float):
    """`agent.ainvoke` com prazo. Em estouro, cancela a execução e levanta `AgentTimeoutError`."""
    try:
        return await asyncio.wait_for(agent.ainvoke(payload, config=config), timeout=timeout_s)
    except asyncio.TimeoutError as e:
        raise AgentTimeoutError(f"agente excedeu {timeout_s:.0f}s") from e
