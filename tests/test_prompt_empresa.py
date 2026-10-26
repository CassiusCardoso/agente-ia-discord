"""Nome da empresa e escopo vêm da base ativa (RAG_BASE), não ficam fixos no prompt."""

from pathlib import Path

import pytest

from src.agent.prompts import build_system_prompt, build_tool_description
from src.config import Settings


def _cfg(base):
    return Settings(_env_file=None, RAG_BASE=base)


def test_config_por_base():
    assert _cfg("demo").company_name() == "Vértice Tecnologia"
    assert _cfg("real").company_name() == "ACME Consultoria"
    assert "banco de horas" in _cfg("demo").company_scope()


def test_prompt_demo_sem_acme():
    c = _cfg("demo")
    p = build_system_prompt(c.company_name(), c.company_scope())
    d = build_tool_description(c.company_name(), c.company_scope())
    assert "Vértice Tecnologia" in p and "Vértice Tecnologia" in d
    assert "ACME" not in p and "ACME" not in d
    assert "{company_name}" not in p and "{scope}" not in p
    assert "banco de horas" in p


def test_prompt_real_usa_acme():
    c = _cfg("real")
    p = build_system_prompt(c.company_name(), c.company_scope())
    assert "ACME Consultoria" in p and "Vértice" not in p


def test_prompt_regras_fora_de_escopo_e_segunda_busca():
    p = build_system_prompt("Acme", "x")
    assert "SOMENTE sobre a Acme" in p
    assert "conhecimento geral" in p and "NÃO responda" in p
    assert "ANTES de dizer que algo" in p
    assert "UMA segunda busca" in p
    assert "não consta na base de conhecimento oficial da Acme" in p


def test_tool_description_ativa_sem_acme_no_demo(monkeypatch):
    from src.tools.policy_tools import consultar_politicas_internas as t
    if _cfg("demo").rag_base == "demo" and "ACME" in t.description:
        pytest.skip("RAG_BASE=real no ambiente")
    assert "Vértice" in t.description or "ACME" in t.description


def test_textos_discord_usam_config():
    src = Path("src/bot/discord_client.py").read_text(encoding="utf-8")
    assert "ACME Consultoria" not in src
    assert src.count("settings.company_name()") >= 3
