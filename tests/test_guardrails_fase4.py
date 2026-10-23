"""Testes da Fase 4: filtro de saída, rate limiter e erro genérico (sem rede, sem LLM real)."""

import asyncio
from types import SimpleNamespace

import discord
import pytest

from src.bot import discord_client as dc
from src.core.metrics import metrics_collector
from src.core.rate_limiter import SlidingWindowRateLimiter
from src.core.security import filter_output

CPF_VALIDO = "529.982.247-25"
CPF_VALIDO_RAW = "52998224725"
CPF_INVALIDO_RAW = "12345678900"


# --------------------------- filtro de saída ---------------------------

def test_filter_output_mascara_cpf_valido():
    out, flags = filter_output(f"O CPF do colaborador é {CPF_VALIDO} e também {CPF_VALIDO_RAW}.")
    assert CPF_VALIDO not in out and CPF_VALIDO_RAW not in out
    assert out.count("[CPF_PROTEGIDO]") == 2
    assert flags == ["CPF_MASKED"]


def test_filter_output_mascara_segredos():
    gsk = "gsk_" + "a1B2c3D4" * 4
    aiza = "AIza" + "x" * 35
    out, flags = filter_output(f"chave {gsk} e {aiza}; senha: hunter2abc")
    assert gsk not in out and aiza not in out and "hunter2abc" not in out
    assert "SECRET_MASKED" in flags and "CPF_MASKED" not in flags


@pytest.mark.parametrize("texto", [
    "O prazo é de 30 dias corridos.",
    "Pedidos até 15/03/2025 às 11 horas.",
    "A reunião dura 11 horas por semana, de 01/01/2024 a 31/12/2024.",
    "Protocolo 20240315123 (11 dígitos, mas não é CPF).",
    f"Número {CPF_INVALIDO_RAW} não é um CPF válido.",
    "Reembolso de R$ 1.500,00 em até 5 dias úteis.",
    "",
])
def test_filter_output_nao_mascara_falsos_positivos(texto):
    out, flags = filter_output(texto)
    assert out == texto
    assert flags == []


def test_apply_output_filter_registra_metrica(monkeypatch, caplog):
    metrics_collector.reset()
    monkeypatch.setattr(dc.settings, "output_filter_enabled", True)
    with caplog.at_level("WARNING"):
        out = dc.apply_output_filter(f"CPF {CPF_VALIDO}")
    assert CPF_VALIDO not in out
    assert metrics_collector.get_metrics()["guardrails"]["output_masked"] == 1
    assert CPF_VALIDO not in caplog.text  # o log nunca carrega o conteúdo sensível


def test_apply_output_filter_desligado(monkeypatch):
    monkeypatch.setattr(dc.settings, "output_filter_enabled", False)
    assert dc.apply_output_filter(f"CPF {CPF_VALIDO}") == f"CPF {CPF_VALIDO}"


# --------------------------- rate limiter ---------------------------

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_rate_limiter_bloqueia_a_11a_e_libera_apos_janela():
    clock = Clock()
    rl = SlidingWindowRateLimiter(10, 60, clock=clock)
    for _ in range(10):
        assert rl.check(1)[0] is True
    ok, espera = rl.check(1)
    assert ok is False and 0 < espera <= 60
    clock.t += 59
    assert rl.check(1)[0] is False
    clock.t += 1.1
    assert rl.check(1)[0] is True


def test_rate_limiter_isola_usuarios_e_bloqueio_nao_consome_cota():
    clock = Clock()
    rl = SlidingWindowRateLimiter(2, 60, clock=clock)
    assert rl.check("a")[0] and rl.check("a")[0]
    for _ in range(5):
        assert rl.check("a")[0] is False
    assert rl.check("b")[0] is True
    clock.t += 60.1  # insistir não prolongou o bloqueio
    assert rl.check("a")[0] is True


def test_rate_limiter_limpa_usuarios_inativos():
    clock = Clock()
    rl = SlidingWindowRateLimiter(5, 60, clock=clock, cleanup_every=10)
    for uid in range(50):
        rl.check(uid)
    assert rl.tracked_keys() == 50
    clock.t += 120
    for _ in range(10):
        rl.check("ativo")
    assert rl.tracked_keys() == 1


def test_rate_limiter_valida_parametros():
    with pytest.raises(ValueError):
        SlidingWindowRateLimiter(0, 60)


# --------------------------- erro genérico ---------------------------

def test_erro_generico_nao_vaza_excecao_e_log_tem_ref(caplog):
    segredo = "AIza" + "z" * 35
    exc = RuntimeError(f"429 billing https://console.cloud.google.com/billing key={segredo}")
    ref = dc.new_error_reference()
    assert len(ref) == 8 and int(ref, 16) >= 0
    msg = dc.friendly_error_description(ref)
    assert "billing" not in msg and segredo not in msg and "RuntimeError" not in msg
    assert ref in msg
    with caplog.at_level("ERROR"):
        dc.log_operational_error(ref, exc)
    assert ref in caplog.text and "billing" in caplog.text  # detalhe fica no log...
    assert segredo not in caplog.text                        # ...mas sem a chave


# --------------------------- on_message (integração com fakes) ---------------------------

class FakeDM(discord.DMChannel):
    def __init__(self):
        self.sent = []

    async def send(self, **kwargs):
        self.sent.append(kwargs)

    def typing(self):
        class _Ctx:
            async def __aenter__(s):
                return None

            async def __aexit__(s, *a):
                return False
        return _Ctx()


class FakeAgent:
    def __init__(self, reply=None, boom=None):
        self.reply, self.boom, self.calls = reply, boom, 0

    async def ainvoke(self, payload, config=None):
        self.calls += 1
        if self.boom:
            raise self.boom
        return {"messages": [SimpleNamespace(content=self.reply, usage_metadata=None, response_metadata={}, type="ai")]}


def _run_on_message(agent, text, user_id=42):
    channel = FakeDM()
    bot_user = SimpleNamespace(id=1, name="bot")
    fake_self = SimpleNamespace(
        user=bot_user, agent=agent,
        thread_expiry=SimpleNamespace(touch=lambda s: None, maybe_sweep=lambda: None, forget=lambda s: None),
    )
    message = SimpleNamespace(
        author=SimpleNamespace(id=user_id, name="u", display_name="u", bot=False),
        content=text, channel=channel, mentions=[bot_user],
    )
    asyncio.run(dc.EnterpriseAIBot.on_message(fake_self, message))
    return channel.sent


@pytest.fixture
def limiter(monkeypatch):
    rl = SlidingWindowRateLimiter(2, 60, clock=Clock())
    monkeypatch.setattr(dc, "rate_limiter", rl)
    metrics_collector.reset()
    return rl


def test_on_message_filtra_saida_do_agente(limiter):
    agent = FakeAgent(reply=f"O CPF é {CPF_VALIDO}, prazo de 30 dias.")
    sent = _run_on_message(agent, "<@1> qual o prazo?")
    desc = sent[0]["embed"].description
    assert CPF_VALIDO not in desc and "30 dias" in desc


def test_on_message_rate_limit_bloqueia_antes_do_agente(limiter):
    agent = FakeAgent(reply="ok")
    for _ in range(2):
        _run_on_message(agent, "<@1> pergunta")
    sent = _run_on_message(agent, "<@1> pergunta")
    assert agent.calls == 2
    assert "Aguarde" in sent[0]["embed"].description
    m = metrics_collector.get_metrics()
    assert m["total_messages"] == 2  # a bloqueada não conta como chamada de LLM
    assert m["guardrails"]["rate_limited"] == 1


def test_on_message_comandos_admin_nao_consomem_cota(limiter):
    agent = FakeAgent(reply="ok")
    for _ in range(5):
        _run_on_message(agent, "<@1> !custos")
    assert limiter.tracked_keys() == 0
    _run_on_message(agent, "<@1> pergunta")
    assert agent.calls == 1


def test_on_message_erro_nao_vaza_str_da_excecao(limiter):
    agent = FakeAgent(boom=RuntimeError("quota excedida https://billing.example/segredo-xyz"))
    sent = _run_on_message(agent, "<@1> pergunta")
    desc = sent[0]["embed"].description
    assert "segredo-xyz" not in desc and "quota" not in desc and "código" in desc
    assert metrics_collector.get_metrics()["total_messages"] == 1  # falha registrada
