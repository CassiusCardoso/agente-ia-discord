import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from src.bot import chamados_views as cv
from src.integrations.chamados import timer
from src.integrations.chamados.store import ChamadosStore
from src.integrations.jira_client import JiraError, TarefaResumo

UTC = timezone.utc


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def sp(d, h, m=0):
    return datetime(2026, 10, d, h, m, tzinfo=timer.TZ)


class FakeJira:
    def __init__(self):
        self.calls = []
        self.fail_worklog = False
        self.fail_transition = False
        self.fail_update = False

    def transicionar(self, key, cat):
        self.calls.append(("transicionar", key, cat))
        if self.fail_transition:
            raise JiraError("Jira fora do ar.")

    def registrar_worklog(self, key, inicio, seg, comentario=None):
        self.calls.append(("worklog", key, inicio, seg))
        if self.fail_worklog:
            raise JiraError("Jira fora do ar.")
        return "w1"

    def atualizar_worklog(self, key, worklog_id, seg):
        self.calls.append(("atualizar", key, worklog_id, seg))
        if self.fail_update:
            raise JiraError("Jira fora do ar.")

    def n(self, nome):
        return [c for c in self.calls if c[0] == nome]

class FakeChamadosJira:
    base_url = "http://j"

    def __init__(self, tarefas=None, existentes=("LOR-123",)):
        self.tarefas = tarefas or []
        self.existentes = set(existentes)
        self.calls = []
        self.fail_link = False
        self.fail_attach = False
        self.key = "CH-7"

    def tarefas_abertas_do_usuario(self, account_id, termo="", limite=25):
        self.calls.append(("abertas", account_id, termo))
        return [t for t in self.tarefas if termo.lower() in f"{t.key} {t.summary}".lower()]

    def obter_tarefa(self, key):
        self.calls.append(("obter", key))
        if key in self.existentes:
            return TarefaResumo(key, "Corrigir login", f"http://j/browse/{key}")
        return None

    def criar_chamado(self, project, titulo, descricao, resp, sol, sol_nome, labels=None,
                      prioridade=None):
        self.calls.append(("criar", project, titulo, labels, prioridade))
        return MagicMock(key=self.key, url=f"http://j/browse/{self.key}")

    def vincular_issues(self, a, b):
        self.calls.append(("vincular", a, b))
        if self.fail_link:
            raise JiraError("Sem permissão.")

    def anexar(self, key, arquivos):
        self.calls.append(("anexar", key, [a[0] for a in arquivos]))
        if self.fail_attach:
            raise JiraError("Jira fora do ar.")
        return len(arquivos)


@pytest.fixture
def env():
    store = ChamadosStore(":memory:")
    store.upsert_usuario(1, "acc1", "Natália")
    store.upsert_usuario(2, "acc2", "Joyce", "17:00")
    c = store.criar_chamado("CH-1", 1, "Ajuda", responsavel_id=2, thread_id=500)
    return store, FakeJira(), c


# ---- custom_id ----------------------------------------------------------------
def test_custom_ids_roundtrip():
    assert cv.parse_custom_id(cv.build_chamado_id("alternar", 12)) == ("chamado", "alternar", 12)
    assert cv.parse_custom_id(cv.build_chamado_id("resolver", 1)) == ("chamado", "resolver", 1)
    assert cv.parse_custom_id(cv.build_sessao_id("ajustar", 3)) == ("sessao", "ajustar", 3)
    assert cv.parse_custom_id(cv.build_aviso_id("continuar", 7)) == ("aviso", "continuar", 7)


@pytest.mark.parametrize("antigo", ["iniciar", "pausar", "retomar"])
def test_custom_ids_antigos_do_card_viram_alternar(antigo):
    assert cv.parse_custom_id(f"chamado:{antigo}:9") == ("chamado", "alternar", 9)
    item = run(cv.ChamadoButton.from_custom_id(
        None, None, cv.ChamadoButton.__discord_ui_compiled_template__.fullmatch(f"chamado:{antigo}:9")))
    assert (item.acao, item.chamado_id) == ("alternar", 9)
    assert item.item.custom_id == "chamado:alternar:9"


@pytest.mark.parametrize("bad", ["", "chamado:x:1", "chamado:pausar:", "chamado:pausar:1:2",
                                 "sessao:iniciar:1", "aviso:confirmar:1", "jira:sprint:HOR"])
def test_custom_id_invalido(bad):
    assert cv.parse_custom_id(bad) is None


def test_build_id_invalido():
    with pytest.raises(ValueError):
        cv.build_chamado_id("apagar", 1)
    with pytest.raises(ValueError):
        cv.build_chamado_id("pausar", 1)  # só o legado casa; novos ids são 'alternar'


def test_dynamic_items_casam_com_templates():
    for item, cid in ((cv.ChamadoButton, "chamado:alternar:5"), (cv.ChamadoButton, "chamado:retomar:5"),
                      (cv.ChamadoButton, "chamado:resolver:5"), (cv.SessaoButton, "sessao:descartar:5"),
                      (cv.AvisoButton, "aviso:pausar:5")):
        assert item.__discord_ui_compiled_template__.fullmatch(cid)


# ---- formatação do card ---------------------------------------------------------
def test_estado_botoes():
    assert cv.estado_botoes("aberto") == {"alternar": True, "resolver": True}
    assert not any(cv.estado_botoes("resolvido").values())


def test_card_view_rotulos_e_resolvido_sem_botoes(env):
    store, _, c = env
    def rotulos(ch):
        v = cv.build_card_view(ch)
        return {i.item.custom_id: i.item.label for i in v.children}
    assert rotulos(c) == {f"chamado:alternar:{c.id}": "▶ Iniciar", f"chamado:resolver:{c.id}": "✅ Resolver"}
    sessao = store.iniciar_sessao(c.id, 2, sp(13, 14))
    assert rotulos(store.get_chamado(c.id))[f"chamado:alternar:{c.id}"] == "⏸ Pausar"
    store.pausar_sessao(sessao.id, sp(13, 15))
    assert cv.build_card_view(store.get_chamado(c.id)).children[0].item.label == "▶ Iniciar"
    r = store.atualizar_status(c.id, "resolvido", sp(13, 18))
    assert cv.build_card_view(r) is None


def test_format_estado_em_cada_estado(env):
    store, _, c = env
    assert cv.format_estado(c, None, 0) == "🆕 Aguardando início"
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    txt = cv.format_estado(store.get_chamado(c.id), s, 0)
    assert txt == (f"⏱ Em andamento desde <t:{int(s.inicio.timestamp())}:t> "
                   f"(<t:{int(s.inicio.timestamp())}:R>) · Registrado: 0min")
    p = store.pausar_sessao(s.id, sp(13, 14, 3))
    pausado = store.get_chamado(c.id)
    assert cv.format_estado(pausado, None, 180) == "⏸ Pausado · Registrado: 3min"
    assert cv.format_estado(pausado, None, 180, pendentes=1).endswith(" · ⚠️ registro pendente no Jira")
    auto = cv.format_estado(pausado, None, 7500, pausa_auto_fim=sp(13, 17))
    assert auto == "⏸ Pausado automaticamente às 17:00 · Registrado: 2h05"
    store.atualizar_status(c.id, "resolvido", sp(13, 18))
    assert cv.format_estado(store.get_chamado(c.id), None, 3600) == "✅ Resolvido por <@2> · Total: 1h00"


def test_status_text_for_usa_pausa_automatica_e_pendentes(env):
    store, _, c = env
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    store.pausar_sessao(s.id, sp(13, 17), auto=True)
    txt = cv.status_text_for(store, store.get_chamado(c.id))
    assert "Pausado automaticamente às 17:00" in txt and "registro pendente" in txt


def test_card_embed_compacto_e_cores():
    e = cv.build_card_embed(key="CH-7", url="http://j/CH-7", solicitante_id=1, responsavel_id=2,
                            descricao="x " * 400, tarefa="LOR-2", tarefa_url="http://j/browse/LOR-2",
                            status_text="🆕 Aguardando início", tipo="Ambiente/acesso",
                            urgencia="Normal")
    assert e.title == "CH-7 · Ambiente/acesso" and e.url == "http://j/CH-7"
    l1, quote, vazio, estado = e.description.split("\n")
    assert l1 == "<@1> → <@2> · Urgência Normal · Tarefa: [LOR-2](http://j/browse/LOR-2)"
    assert quote.startswith("> x x") and quote.endswith("…") and len(quote) <= 305
    assert vazio == "" and estado == "🆕 Aguardando início" and not e.fields
    assert e.colour.value == 0x2563EB
    cv.atualizar_embed_card(e, "⏸ Pausado · Registrado: 3min", "pausado")
    assert e.description.endswith("\n\n⏸ Pausado · Registrado: 3min") and e.colour.value == 0x6B7280
    assert e.description.count("Urgência") == 1
    sem = cv.build_card_embed(key="CH-7", url=None, solicitante_id=1, responsavel_id=2,
                              descricao="d", tarefa=None, tarefa_url=None, status_text="s")
    assert sem.title == "CH-7" and "Tarefa" not in sem.description


def test_atualizar_embed_card_antigo_usa_campo_status():
    e = discord.Embed(description="desc")
    e.add_field(name="Status", value="velho")
    cv.atualizar_embed_card(e, "novo", "em_andamento")
    assert [f.value for f in e.fields] == ["novo"] and e.description == "desc"
    assert e.colour.value == 0xEAB308


def test_set_status_field_substitui_e_cria():
    e = discord.Embed()
    e.add_field(name="Status", value="a")
    cv.set_status_field(e, "novo")
    assert [f.value for f in e.fields if f.name == "Status"] == ["novo"]
    e2 = discord.Embed()
    cv.set_status_field(e2, "x")
    assert e2.fields[0].name == "Status"


def test_format_resolvido_so_menciona_o_solicitante(env):
    _, _, c = env
    txt = cv.format_resolvido(c, 3600, 0, "Joyce <@&123456789012345678> @everyone")
    assert txt.startswith("<@1> ✅ Resolvido por Joyce") and "Total: 1h00" in txt
    assert "<@&123456789012345678>" not in txt and "@everyone" not in txt
    assert "pendente" in cv.format_resolvido(c, 0, 1, "J")

def test_thread_name_limita_100():
    assert len(cv.thread_name("CH-1", "x" * 300)) == 100
    assert cv.thread_name("CH-1", "a\n b").startswith("CH-1 · a b")


def test_normalizar_tarefa():
    assert cv.normalizar_tarefa(" lor-123 ") == "LOR-123"
    assert cv.normalizar_tarefa("  ") is None
    with pytest.raises(ValueError):
        cv.normalizar_tarefa("123")


def test_verificar_vinculos(env):
    store, _, _ = env
    assert cv.verificar_vinculos(store, 1, 2)[2] is None
    erro = cv.verificar_vinculos(store, 1, 99)[2]
    assert "<@99>" in erro and "<@1>" not in erro and "administrador" in erro and "/vincular-jira" not in erro


# ---- permissões e fluxos ------------------------------------------------------
def test_so_responsavel_pode_iniciar(env):
    store, jira, c = env
    with pytest.raises(cv.ChamadoErro):
        run(cv.acao_iniciar(store, lambda: jira, c.id, 1, sp(13, 10)))
    assert store.sessao_aberta_do_chamado(c.id) is None


def test_iniciar_transiciona_so_na_primeira_vez(env):
    store, jira, c = env
    _, s, aviso = run(cv.acao_iniciar(store, lambda: jira, c.id, 2, sp(13, 10)))
    assert aviso is None and s.corte == sp(13, 17)
    assert ("transicionar", "CH-1", "indeterminate") in jira.calls
    cv.acao_pausar(store, c.id, 2, sp(13, 11))
    jira.calls.clear()
    run(cv.acao_iniciar(store, lambda: jira, c.id, 2, sp(13, 12)))
    assert jira.calls == []


def test_falha_no_jira_nao_bloqueia_cronometro(env):
    store, jira, c = env
    jira.fail_transition = True
    _, s, aviso = run(cv.acao_iniciar(store, lambda: jira, c.id, 2, sp(13, 10)))
    assert s is not None and "Jira fora do ar" in aviso
    assert store.sessao_aberta_do_chamado(c.id) is not None


def test_iniciar_em_outro_chamado_aponta_o_topico(env):
    store, jira, c = env
    c2 = store.criar_chamado("CH-2", 1, "Outro", responsavel_id=2, thread_id=777)
    run(cv.acao_iniciar(store, lambda: jira, c.id, 2, sp(13, 10)))
    with pytest.raises(cv.ChamadoErro) as e:
        run(cv.acao_iniciar(store, lambda: jira, c2.id, 2, sp(13, 11)))
    assert "<#500>" in e.value.msg and "CH-1" in e.value.msg


# ---- alternar: iniciar / pausar registra direto ------------------------------------
def alternar(store, jira, c, user, now):
    return run(cv.acao_alternar(store, lambda: jira, c.id, user, now))


def test_alternar_so_responsavel(env):
    store, jira, c = env
    with pytest.raises(cv.ChamadoErro):
        alternar(store, jira, c, 1, sp(13, 10))
    assert store.sessao_aberta_do_chamado(c.id) is None


def test_alternar_inicia_e_depois_pausa_registrando_no_jira(env):
    store, jira, c = env
    r = alternar(store, jira, c, 2, sp(13, 14))
    assert r.acao == "iniciou" and r.sessao.status == "aberta" and not r.registrada
    assert jira.n("transicionar") == [("transicionar", "CH-1", "indeterminate")]
    r = alternar(store, jira, c, 2, sp(13, 14, 3))
    assert r.acao == "pausou" and r.registrada
    assert r.sessao.status == "enviada" and r.sessao.duracao_confirmada_seg == 180
    assert jira.n("worklog")[0][1:] == ("CH-1", sp(13, 14).astimezone(UTC), 180) or \
        jira.n("worklog")[0][3] == 180
    assert store.total_segundos_enviados(c.id) == 180
    assert r.chamado.status == "pausado"
    assert store.sessoes_pendentes() == []
    # retomar não transiciona de novo
    alternar(store, jira, c, 2, sp(13, 15))
    assert len(jira.n("transicionar")) == 1


def test_pausa_curta_registra_no_minimo_1_minuto(env):
    store, jira, c = env
    alternar(store, jira, c, 2, sp(13, 14))
    r = alternar(store, jira, c, 2, sp(13, 14) + timedelta(seconds=5))
    assert r.sessao.duracao_confirmada_seg == 60


def test_falha_do_jira_ao_pausar_deixa_pendente(env):
    store, jira, c = env
    alternar(store, jira, c, 2, sp(13, 14))
    jira.fail_worklog = True
    r = alternar(store, jira, c, 2, sp(13, 15))
    assert r.acao == "pausou" and not r.registrada and r.sessao.status == "pendente"
    assert len(store.sessoes_pendentes()) == 1 and store.total_segundos_enviados(c.id) == 0
    assert "registro pendente" in cv.status_text_for(store, store.get_chamado(c.id))


def test_falha_na_transicao_nao_bloqueia_cronometro(env):
    store, jira, c = env
    jira.fail_transition = True
    r = alternar(store, jira, c, 2, sp(13, 10))
    assert r.sessao is not None and "Jira fora do ar" in r.aviso
    assert store.sessao_aberta_do_chamado(c.id) is not None


def test_alternar_chamado_resolvido_e_outro_chamado(env):
    store, jira, c = env
    c2 = store.criar_chamado("CH-2", 1, "Outro", responsavel_id=2, thread_id=777)
    alternar(store, jira, c, 2, sp(13, 10))
    with pytest.raises(cv.ChamadoErro) as e:
        alternar(store, jira, c2, 2, sp(13, 11))
    assert "<#500>" in e.value.msg and "CH-1" in e.value.msg
    alternar(store, jira, c, 2, sp(13, 12))
    run(cv.acao_resolver(store, lambda: jira, c.id, 2, sp(13, 13)))
    with pytest.raises(cv.ChamadoErro):
        alternar(store, jira, c, 2, sp(13, 14))


def test_clique_duplo_em_alternar_nao_duplica_worklog(env):
    store, jira, c = env
    alternar(store, jira, c, 2, sp(13, 14))
    original = jira.registrar_worklog

    def lento(*args):
        import time
        time.sleep(0.2)
        return original(*args)

    jira.registrar_worklog = lento

    async def dois_cliques():
        return await asyncio.gather(
            cv.acao_alternar(store, lambda: jira, c.id, 2, sp(13, 15)),
            cv.acao_alternar(store, lambda: jira, c.id, 2, sp(13, 15)),
            return_exceptions=True)

    r = run(dois_cliques())
    assert sum(isinstance(x, cv.ChamadoErro) for x in r) == 1
    assert len(jira.n("worklog")) == 1
    assert store.get_chamado(c.id).status == "pausado"
    assert not cv._ENVIANDO and not cv._ALTERNANDO


def test_clique_duplo_em_registrar_gera_um_so_worklog(env):
    store, jira, c = env
    run(cv.acao_iniciar(store, lambda: jira, c.id, 2, sp(13, 14)))
    p = cv.acao_pausar(store, c.id, 2, sp(13, 15))
    original = jira.registrar_worklog

    def lento(*args):
        import time
        time.sleep(0.2)
        return original(*args)

    jira.registrar_worklog = lento

    async def dois():
        return await asyncio.gather(cv.acao_registrar(store, lambda: jira, p.id),
                                    cv.acao_registrar(store, lambda: jira, p.id),
                                    return_exceptions=True)

    r = run(dois())
    assert sum(isinstance(x, cv.ChamadoErro) for x in r) == 1
    assert len(jira.n("worklog")) == 1 and store.get_sessao(p.id).status == "enviada"
    assert p.id not in cv._ENVIANDO
    with pytest.raises(cv.ChamadoErro):  # já processada
        run(cv.acao_registrar(store, lambda: jira, p.id))


# ---- ajustar após o envio ---------------------------------------------------------
def test_ajustar_atualiza_jira_e_store(env):
    store, jira, c = env
    alternar(store, jira, c, 2, sp(13, 14))
    s = alternar(store, jira, c, 2, sp(13, 14, 3)).sessao
    with pytest.raises(cv.ChamadoErro):  # só o dono
        run(cv.acao_ajustar(store, lambda: jira, s.id, 1, 5400))
    novo = run(cv.acao_ajustar(store, lambda: jira, s.id, 2, 5400))
    assert novo.duracao_confirmada_seg == 5400 and novo.status == "enviada"
    assert jira.n("atualizar") == [("atualizar", "CH-1", "w1", 5400)]
    assert store.total_segundos_enviados(c.id) == 5400
    with pytest.raises(cv.ChamadoErro):
        run(cv.acao_ajustar(store, lambda: jira, s.id, 2, 0))


def test_ajustar_com_jira_fora_nao_altera_o_store(env):
    store, jira, c = env
    alternar(store, jira, c, 2, sp(13, 14))
    s = alternar(store, jira, c, 2, sp(13, 14, 3)).sessao
    jira.fail_update = True
    with pytest.raises(cv.ChamadoErro) as e:
        run(cv.acao_ajustar(store, lambda: jira, s.id, 2, 5400))
    assert "Jira fora do ar" in e.value.msg
    assert store.get_sessao(s.id).duracao_confirmada_seg == 180


def test_ajustar_sessao_pendente_ou_aberta_e_recusado(env):
    store, jira, c = env
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    with pytest.raises(cv.ChamadoErro):
        run(cv.acao_ajustar(store, lambda: jira, s.id, 2, 600))
    jira.fail_worklog = True
    p = alternar(store, jira, c, 2, sp(13, 15)).sessao
    with pytest.raises(cv.ChamadoErro):
        run(cv.acao_ajustar(store, lambda: jira, p.id, 2, 600))
    assert jira.n("atualizar") == []


# ---- resolver ---------------------------------------------------------------------
def test_resolver_com_sessao_aberta_registra_e_calcula_total_depois(env):
    store, jira, c = env
    alternar(store, jira, c, 2, sp(13, 14))
    with pytest.raises(cv.ChamadoErro):
        run(cv.acao_resolver(store, lambda: jira, c.id, 1, sp(13, 15)))
    r = run(cv.acao_resolver(store, lambda: jira, c.id, 2, sp(13, 15)))
    assert r.erro_jira is None and r.chamado.status == "resolvido"
    assert r.registrada and r.sessao.status == "enviada" and r.pendentes == 0
    assert r.total_seg == 3600  # o bug antigo mostrava 0min (total calculado antes)
    assert ("transicionar", "CH-1", "done") in jira.calls
    msg = cv.format_resolvido(r.chamado, r.total_seg, r.pendentes, "Joyce")
    assert msg == "<@1> ✅ Resolvido por Joyce · Total: 1h00"


def test_resolver_com_jira_fora_no_worklog_sinaliza_pendente(env):
    store, jira, c = env
    alternar(store, jira, c, 2, sp(13, 14))
    jira.fail_worklog = True
    r = run(cv.acao_resolver(store, lambda: jira, c.id, 2, sp(13, 15)))
    assert r.chamado.status == "resolvido" and not r.registrada and r.pendentes == 1
    assert r.total_seg == 0 and r.sessao.status == "pendente"
    assert "registro pendente" in cv.format_resolvido(r.chamado, r.total_seg, r.pendentes, "J")


def test_resolver_falha_jira_nao_resolve(env):
    store, jira, c = env
    jira.fail_transition = True
    r = run(cv.acao_resolver(store, lambda: jira, c.id, 2, sp(13, 15)))
    assert r.erro_jira and store.get_chamado(c.id).status != "resolvido"


def test_criar_chamado_jira_falha_no_vinculo_nao_desfaz():
    jira = MagicMock()
    jira.criar_chamado.return_value = MagicMock(key="CH-9", url="http://j/CH-9")
    jira.vincular_issues.side_effect = JiraError("Tarefa não encontrada.")
    sol = MagicMock(jira_account_id="a", jira_nome="N")
    resp = MagicMock(jira_account_id="b")
    issue, aviso = run(cv.criar_chamado_jira(jira, "CH", "t", "d", resp, sol, "LOR-1"))
    assert issue.key == "CH-9" and "LOR-1" in aviso and "Tarefa não encontrada" in aviso
    jira.criar_chamado.assert_called_once_with("CH", "t", "d", "b", "a", "N", labels=None,
                                               prioridade=None)


# ---- loop (5 min) --------------------------------------------------------------------
def rodar_ciclo(store, jira, now):
    atualizados = []

    async def card(cid):
        atualizados.append(cid)

    return run(cv.processar_cortes(store, lambda: jira, now, card)), atualizados


def test_loop_pausa_vencidas_no_corte_e_registra_sem_mensagens(env):
    store, jira, c = env
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))  # corte 17:00
    assert rodar_ciclo(store, jira, sp(13, 16, 59)) == ((0, 0), [])
    (pausadas, reenviadas), atualizados = rodar_ciclo(store, jira, sp(13, 17, 10))
    assert (pausadas, reenviadas) == (1, 0) and atualizados == [c.id]
    p = store.get_sessao(s.id)
    assert p.status == "enviada" and p.auto_pausada and p.fim == sp(13, 17)
    assert p.duracao_confirmada_seg == 3 * 3600
    assert "automaticamente às 17:00" in cv.status_text_for(store, store.get_chamado(c.id))
    assert rodar_ciclo(store, jira, sp(13, 17, 20)) == ((0, 0), [])  # nada repetido
    assert len(jira.n("worklog")) == 1


def test_loop_reenvia_pendentes(env):
    store, jira, c = env
    alternar(store, jira, c, 2, sp(13, 14))
    jira.fail_worklog = True
    p = alternar(store, jira, c, 2, sp(13, 15)).sessao
    assert rodar_ciclo(store, jira, sp(13, 15, 5))[0] == (0, 0)  # Jira ainda fora
    assert store.get_sessao(p.id).status == "pendente"
    jira.fail_worklog = False
    (pausadas, reenviadas), atualizados = rodar_ciclo(store, jira, sp(13, 15, 10))
    assert (pausadas, reenviadas) == (0, 1) and atualizados == [c.id]
    assert store.get_sessao(p.id).status == "enviada"
    assert store.total_segundos_enviados(c.id) == 3600


def test_loop_auto_pausa_com_jira_fora_fica_pendente_e_tenta_depois(env):
    store, jira, c = env
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    jira.fail_worklog = True
    (pausadas, _), atualizados = rodar_ciclo(store, jira, sp(13, 17, 10))
    assert pausadas == 1 and atualizados == [c.id]  # card atualizado com "pendente"
    assert store.get_sessao(s.id).status == "pendente"
    jira.fail_worklog = False
    assert rodar_ciclo(store, jira, sp(13, 17, 15))[0] == (0, 1)
    assert store.get_sessao(s.id).status == "enviada"


def test_loop_uma_falha_nao_para_as_demais(env):
    store, jira, c = env
    store.upsert_usuario(3, "acc3", "Ana")
    c2 = store.criar_chamado("CH-2", 1, "Outro", responsavel_id=3, thread_id=600)
    s1 = store.iniciar_sessao(c.id, 2, sp(13, 14))
    s2 = store.iniciar_sessao(c2.id, 3, sp(13, 14))

    async def card(cid):
        if cid == c.id:
            raise RuntimeError("card apagado")

    assert run(cv.processar_cortes(store, lambda: jira, sp(13, 17, 5), card)) == (2, 0)
    assert store.get_sessao(s1.id).status == "enviada" and store.get_sessao(s2.id).status == "enviada"


def test_loop_jira_inacessivel_nao_levanta(env):
    store, jira, c = env
    store.iniciar_sessao(c.id, 2, sp(13, 14))

    def sem_jira():
        raise JiraError("não configurado")

    async def card(cid): pass

    assert run(cv.processar_cortes(store, sem_jira, sp(13, 17, 5), card)) == (1, 0)
    assert len(store.sessoes_pendentes()) == 1


# ---- localizar o card ---------------------------------------------------------------
def test_localizar_card_novo_fica_no_canal_pai(env):
    store, _, c = env
    c = store.vincular_thread(c.id, 900, 900)
    pai = MagicMock()
    pai.fetch_message = AsyncMock(return_value="CARD")
    thread = MagicMock()
    thread.parent = pai
    client = MagicMock()
    client.get_channel.return_value = thread
    assert run(cv.localizar_card(client, c)) == "CARD"
    pai.fetch_message.assert_awaited_once_with(900)


def test_localizar_card_novo_sem_topico_usa_canal_configurado(env, monkeypatch):
    store, _, c = env
    c = store.vincular_thread(c.id, 900, 900)
    monkeypatch.setenv("CHAMADOS_CHANNEL_ID", "42")
    pai = MagicMock()
    pai.fetch_message = AsyncMock(return_value="CARD")
    client = MagicMock()
    client.get_channel.side_effect = lambda i: pai if i == 42 else None
    client.fetch_channel = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=404), "x"))
    assert run(cv.localizar_card(client, c)) == "CARD"


def test_localizar_card_antigo_fica_dentro_do_topico(env):
    store, _, c = env
    c = store.vincular_thread(c.id, 500, 501)
    thread = MagicMock(archived=True)
    thread.edit = AsyncMock()
    thread.fetch_message = AsyncMock(return_value="CARD")
    client = MagicMock()
    client.get_channel.return_value = thread
    assert run(cv.localizar_card(client, c)) == "CARD"
    thread.edit.assert_awaited_once_with(archived=False)
    thread.fetch_message.assert_awaited_once_with(501)


def test_localizar_card_sem_vinculo(env):
    store, _, c = env
    with pytest.raises(LookupError):
        run(cv.localizar_card(MagicMock(), c))


def test_refresh_panel_edita_card_novo(env, monkeypatch):
    store, _, c = env
    monkeypatch.setattr(cv, "_store", lambda: store)
    c = store.vincular_thread(c.id, 900, 900)
    embed = cv.build_card_embed(key="CH-1", url=None, solicitante_id=1, responsavel_id=2,
                                descricao="d", tarefa=None, tarefa_url=None,
                                status_text="🆕 Aguardando início")
    msg = MagicMock(embeds=[embed])
    msg.edit = AsyncMock()
    pai = MagicMock()
    pai.fetch_message = AsyncMock(return_value=msg)
    client = MagicMock()
    thread = MagicMock()
    thread.parent = pai
    client.get_channel.return_value = thread
    store.iniciar_sessao(c.id, 2, sp(13, 14))
    run(cv.refresh_panel(client, c.id))
    kw = msg.edit.await_args.kwargs
    assert "Em andamento desde" in kw["embed"].description and kw["embed"].colour.value == 0xEAB308
    assert kw["view"].children[0].item.label == "⏸ Pausar"
    run(cv.refresh_panel(MagicMock(get_channel=MagicMock(side_effect=RuntimeError)), c.id))  # não levanta


# ---- handlers (camada Discord fina) ---------------------------------------------------
def fake_interaction(uid, embed=None):
    i = MagicMock()
    i.user.id = uid
    i.user.display_name = "Joyce"
    i.response.defer = AsyncMock()
    i.response.is_done.return_value = True
    i.response.send_message = AsyncMock()
    i.edit_original_response = AsyncMock()
    i.followup.send = AsyncMock()
    i.message.embeds = [embed] if embed else []
    return i


def card_embed():
    return cv.build_card_embed(key="CH-1", url=None, solicitante_id=1, responsavel_id=2,
                               descricao="d", tarefa=None, tarefa_url=None,
                               status_text="🆕 Aguardando início")


@pytest.fixture
def hnd(env, monkeypatch):
    store, jira, c = env
    monkeypatch.setattr(cv, "_store", lambda: store)
    monkeypatch.setattr(cv, "_jira", lambda: jira)
    clock = {"now": sp(13, 14)}
    monkeypatch.setattr(cv, "_agora", lambda: clock["now"])
    store.vincular_thread(c.id, 900, 900)
    return store, jira, c, clock


def test_handler_iniciar_edita_o_card_sem_mensagens_novas(hnd):
    store, jira, c, clock = hnd
    i = fake_interaction(2, card_embed())
    run(cv.handle_chamado(i, "alternar", c.id))
    i.response.defer.assert_awaited_once()
    kw = i.edit_original_response.await_args.kwargs
    assert "Em andamento desde" in kw["embed"].description
    assert kw["view"].children[0].item.label == "⏸ Pausar"
    i.followup.send.assert_not_awaited()
    i.channel.send.assert_not_called()


def test_handler_pausar_registra_e_oferece_ajustar(hnd):
    store, jira, c, clock = hnd
    run(cv.handle_chamado(fake_interaction(2, card_embed()), "alternar", c.id))
    clock["now"] = sp(13, 14, 3)
    i = fake_interaction(2, card_embed())
    run(cv.handle_chamado(i, "alternar", c.id))
    kw = i.edit_original_response.await_args.kwargs
    assert "Pausado · Registrado: 3min" in kw["embed"].description
    args, fkw = i.followup.send.await_args
    assert args[0] == "⏸ 3min registradas no Jira" and fkw["ephemeral"] is True
    assert isinstance(fkw["view"], cv.AjusteView) and fkw["view"].timeout == 900
    assert [b.label for b in fkw["view"].children] == ["✏️ Ajustar"]


def test_handler_pausar_com_jira_fora_avisa_que_vai_tentar_de_novo(hnd):
    store, jira, c, clock = hnd
    run(cv.handle_chamado(fake_interaction(2, card_embed()), "alternar", c.id))
    jira.fail_worklog = True
    clock["now"] = sp(13, 15)
    i = fake_interaction(2, card_embed())
    run(cv.handle_chamado(i, "alternar", c.id))
    assert "registro pendente" in i.edit_original_response.await_args.kwargs["embed"].description
    assert i.followup.send.await_args.args[0] == cv.MSG_PENDENTE
    assert "view" not in i.followup.send.await_args.kwargs


def test_handler_botao_de_outra_pessoa_e_recusado_antes_do_defer(hnd):
    store, jira, c, clock = hnd
    i = fake_interaction(1, card_embed())
    with pytest.raises(cv.ChamadoErro):
        run(cv.handle_chamado(i, "alternar", c.id))
    i.response.defer.assert_not_awaited()


def test_handler_botao_antigo_pausar_funciona_como_alternar(hnd):
    store, jira, c, clock = hnd
    run(cv.handle_chamado(fake_interaction(2, card_embed()), "iniciar", c.id))
    assert store.sessao_aberta_do_chamado(c.id) is not None
    clock["now"] = sp(13, 14, 10)
    run(cv.handle_chamado(fake_interaction(2, card_embed()), "pausar", c.id))
    assert store.sessao_aberta_do_chamado(c.id) is None and store.total_segundos_enviados(c.id) == 600


def test_handler_resolver_uma_unica_mensagem_com_uma_mencao(hnd):
    store, jira, c, clock = hnd
    run(cv.handle_chamado(fake_interaction(2, card_embed()), "alternar", c.id))
    clock["now"] = sp(13, 15)
    thread = MagicMock(archived=False)
    thread.send = AsyncMock()
    i = fake_interaction(2, card_embed())
    i.client.get_channel.return_value = thread
    run(cv.handle_chamado(i, "resolver", c.id))
    assert store.get_chamado(c.id).status == "resolvido"
    # card sem botões
    assert i.edit_original_response.await_args.kwargs["view"] is None
    assert i.edit_original_response.await_args.kwargs["embed"].colour.value == 0x16A34A
    # uma só mensagem pública, no tópico, mencionando só o solicitante
    thread.send.assert_awaited_once()
    assert thread.send.await_args.args[0] == "<@1> ✅ Resolvido por Joyce · Total: 1h00"
    am = thread.send.await_args.kwargs["allowed_mentions"]
    assert [u.id for u in am.users] == [1] and am.roles is False and am.everyone is False
    i.channel.send.assert_not_called()
    # ephemeral com Ajustar (acabou de registrar)
    args, fkw = i.followup.send.await_args
    assert args[0] == "✅ 1h00 registradas no Jira" and isinstance(fkw["view"], cv.AjusteView)


def test_handler_resolver_falha_no_jira_mantem_aberto_sem_aviso_publico(hnd):
    store, jira, c, clock = hnd
    jira.fail_transition = True
    thread = MagicMock(archived=False)
    thread.send = AsyncMock()
    i = fake_interaction(2, card_embed())
    i.client.get_channel.return_value = thread
    run(cv.handle_chamado(i, "resolver", c.id))
    assert store.get_chamado(c.id).status != "resolvido"
    thread.send.assert_not_awaited()
    assert "O chamado continua aberto" in i.followup.send.await_args.args[0]


def test_ajuste_modal_atualiza_jira_card_e_responde_ephemeral(hnd):
    store, jira, c, clock = hnd
    run(cv.handle_chamado(fake_interaction(2, card_embed()), "alternar", c.id))
    clock["now"] = sp(13, 14, 3)
    run(cv.handle_chamado(fake_interaction(2, card_embed()), "alternar", c.id))
    s = store.sessoes_do_chamado(c.id)[0]

    async def go():
        modal = cv.AjusteModal(s)
        assert modal.duracao.default == "3min" and timer.parse_duracao(modal.duracao.default) == 180
        modal.duracao._value = "1h30"
        i = fake_interaction(2)
        i.client.get_channel.return_value = None
        await modal.on_submit(i)
        return i

    i = run(go())
    assert i.followup.send.await_args.args[0] == "Ajustado para 1h30"
    assert jira.n("atualizar")[-1] == ("atualizar", "CH-1", "w1", 5400)
    assert store.total_segundos_enviados(c.id) == 5400


def test_ajuste_modal_duracao_invalida_nao_chama_jira(hnd):
    store, jira, c, clock = hnd
    run(cv.handle_chamado(fake_interaction(2, card_embed()), "alternar", c.id))
    clock["now"] = sp(13, 14, 3)
    run(cv.handle_chamado(fake_interaction(2, card_embed()), "alternar", c.id))
    s = store.sessoes_do_chamado(c.id)[0]

    async def go():
        modal = cv.AjusteModal(s)
        modal.duracao._value = "abc"
        i = fake_interaction(2)
        await modal.on_submit(i)
        return i

    i = run(go())
    assert "reconhecida" in i.followup.send.await_args.args[0]
    assert jira.n("atualizar") == []


# ---- botões de mensagens antigas ---------------------------------------------------------
def test_sessao_ajustar_e_descartar_antigos_mandam_usar_o_card(hnd):
    store, jira, c, clock = hnd
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    store.pausar_sessao(s.id, sp(13, 15))
    for acao in ("ajustar", "descartar", "confirmar"):
        if acao == "confirmar":
            continue
        with pytest.raises(cv.ChamadoErro) as e:
            run(cv.handle_sessao_legado(fake_interaction(2), acao, s.id))
        assert e.value.msg == cv.MSG_VERSAO_ANTERIOR
    assert store.get_sessao(s.id).status == "pendente"


def test_sessao_confirmar_antigo_registra_se_pendente(hnd):
    store, jira, c, clock = hnd
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    store.pausar_sessao(s.id, sp(13, 15))
    with pytest.raises(cv.ChamadoErro):  # só o dono
        run(cv.handle_sessao_legado(fake_interaction(1), "confirmar", s.id))
    i = fake_interaction(2)
    run(cv.handle_sessao_legado(i, "confirmar", s.id))
    assert store.get_sessao(s.id).status == "enviada" and len(jira.n("worklog")) == 1
    assert "registradas no Jira" in i.edit_original_response.await_args.kwargs["content"]
    with pytest.raises(cv.ChamadoErro) as e:  # segunda vez: já processada
        run(cv.handle_sessao_legado(fake_interaction(2), "confirmar", s.id))
    assert e.value.msg == cv.MSG_VERSAO_ANTERIOR


def test_aviso_antigo_manda_usar_o_card(hnd):
    i = fake_interaction(2)
    run(cv.AvisoButton("continuar", 5).callback(i))
    assert i.followup.send.await_args.args[0] == cv.MSG_VERSAO_ANTERIOR

# ---- filtro do on_message -----------------------------------------------------
def _msg(channel):
    m = MagicMock()
    m.author.bot = False
    m.channel = channel
    m.content = "oi"
    m.reply = AsyncMock()
    return m


def test_on_message_ignora_topico_de_chamado(env, monkeypatch):
    from src.bot.discord_client import EnterpriseAIBot
    store, _, c = env
    monkeypatch.setattr(cv, "_store", lambda: store)
    bot = MagicMock()
    bot.agent.ainvoke = AsyncMock()
    thread = MagicMock(spec=discord.Thread)
    thread.id = 500
    thread.send = AsyncMock()
    run(EnterpriseAIBot.on_message(bot, _msg(thread)))
    bot.agent.ainvoke.assert_not_awaited()
    thread.send.assert_not_awaited()


def test_on_message_outros_topicos_seguem_para_a_llm(env, monkeypatch):
    from src.bot.discord_client import EnterpriseAIBot
    store, _, c = env
    monkeypatch.setattr(cv, "_store", lambda: store)
    bot = MagicMock()
    bot.agent.ainvoke = AsyncMock(side_effect=RuntimeError("chegou na LLM"))
    thread = MagicMock(spec=discord.Thread)
    thread.id = 12345
    thread.send = AsyncMock()
    thread.typing.return_value.__aenter__ = AsyncMock()
    thread.typing.return_value.__aexit__ = AsyncMock(return_value=False)
    run(EnterpriseAIBot.on_message(bot, _msg(thread)))
    bot.agent.ainvoke.assert_awaited()


def test_is_chamado_thread_tolera_falha_do_store(monkeypatch):
    def boom():
        raise RuntimeError("db")
    monkeypatch.setattr(cv, "_store", boom)
    assert cv.is_chamado_thread(1) is False


# ---- /chamado: autocomplete, textos, títulos ---------------------------------
def T(key, summary="Algo"):
    return TarefaResumo(key, summary, f"http://j/browse/{key}")


def test_autocomplete_nao_cadastrado_retorna_vazio(env):
    store, _, _ = env
    jira = FakeChamadosJira([T("LOR-1")])
    assert run(cv.opcoes_tarefa(store, lambda: jira, 99, "")) == []
    assert jira.calls == []


def test_autocomplete_filtra_e_trunca(env):
    store, _, _ = env
    jira = FakeChamadosJira([T("LOR-1", "Login"), T("LOR-2", "x" * 200)])
    assert run(cv.opcoes_tarefa(store, lambda: jira, 1, "login")) == [("LOR-1 · Login", "LOR-1")]
    ops = run(cv.opcoes_tarefa(store, lambda: jira, 1, ""))
    assert len(ops) == 2 and len(ops[1][0]) == 100 and ops[1][1] == "LOR-2"
    assert ("abertas", "acc1", "login") in jira.calls


def test_autocomplete_erro_e_timeout_retornam_vazio(env, monkeypatch):
    store, _, _ = env

    class Boom:
        def tarefas_abertas_do_usuario(self, *a, **k):
            raise JiraError("fora")

    assert run(cv.opcoes_tarefa(store, lambda: Boom(), 1, "")) == []

    class Lento:
        def tarefas_abertas_do_usuario(self, *a, **k):
            import time
            time.sleep(0.3)
            return [T("LOR-1")]

    monkeypatch.setattr(cv, "AUTOCOMPLETE_TIMEOUT", 0.05)
    assert run(cv.opcoes_tarefa(store, lambda: Lento(), 1, "")) == []


def test_autocomplete_inclui_key_digitada_primeiro(env):
    store, _, _ = env
    jira = FakeChamadosJira([T("LOR-1")])
    ops = run(cv.opcoes_tarefa(store, lambda: jira, 1, "xyz-99"))
    assert ops[0] == ("XYZ-99", "XYZ-99")
    ops = run(cv.opcoes_tarefa(store, lambda: FakeChamadosJira([T("LOR-1")]), 1, "lor-1"))
    assert [v for _, v in ops] == ["LOR-1"]  # já na lista: não duplica
    assert run(cv.opcoes_tarefa(store, lambda: jira, 1, "login")) == []  # texto comum não vira key


def test_texto_travado():
    com = cv.texto_travado("LOR-123", "Corrigir login", "Joyce", "Natália")
    assert com == "🔒 **Tarefa:** LOR-123 · Corrigir login\nResponsável: Joyce · Solicitante: Natália"
    assert cv.texto_travado("LOR-123", None, "J", "N").startswith("🔒 **Tarefa:** LOR-123\n")
    sem = cv.texto_travado(None, None, "J", "N")
    assert "Sem tarefa relacionada" in sem and "nova demanda" in sem and "Responsável: J" in sem


def test_titulos_e_nomes_com_e_sem_tarefa():
    assert cv.titulo_jira("Bug", "LOR-1", "Login quebra", "desc") == "Bug · LOR-1 · Login quebra"
    longa = "palavra " * 30
    t = cv.titulo_jira("Bug", None, None, longa)
    assert t.startswith("Bug · palavra") and t.endswith("…") and len(t) <= 100
    assert cv.nome_topico("CH-7", "Bug", "LOR-1", "desc") == "CH-7 · Bug · LOR-1"
    n = cv.nome_topico("CH-7", "Bug", None, longa)
    assert n.startswith("CH-7 · Bug · palavra") and len(n) <= 100
    assert len(cv.nome_topico("CH-7", "Bug", None, "x" * 500)) <= 100


def test_cortar_palavra():
    assert cv.cortar_palavra("a  b\nc", 10) == "a b c"
    assert cv.cortar_palavra("aaaa bbbb cccc", 9) == "aaaa bbbb…"
    assert cv.cortar_palavra("aaaa bbbb cccc", 6) == "aaaa…"


def test_label_jira():
    assert cv.label_jira("revisao-de-codigo") == "chamado-revisao-de-codigo"
    assert all(" " not in cv.label_jira(s) for s, _ in cv.TIPOS)


def test_validar_pre_modal(env):
    store, _, _ = env
    assert cv.validar_pre_modal(store, 1, 2, False, " lor-9 ", True) == "LOR-9"
    assert cv.validar_pre_modal(store, 1, 2, False, None, True) is None
    for args in [(1, 2, True, None, True), (1, 1, False, None, True), (1, 2, False, None, False),
                 (1, 99, False, None, True), (1, 2, False, "abc", True)]:
        with pytest.raises(cv.ChamadoErro):
            cv.validar_pre_modal(store, *args)


# ---- admin ---------------------------------------------------------------------
def test_checagem_de_admin():
    adm = MagicMock()
    adm.guild_permissions = discord.Permissions(administrator=True)
    comum = MagicMock()
    comum.guild_permissions = discord.Permissions(send_messages=True)
    assert cv.e_admin(adm) and not cv.e_admin(comum) and not cv.e_admin(object())
    cv.exigir_admin(adm)
    with pytest.raises(cv.ChamadoErro):
        cv.exigir_admin(comum)


def test_format_usuarios(env):
    store, _, _ = env
    txt = cv.format_usuarios(store.listar_usuarios())
    assert "<@1>" in txt and "Joyce" in txt and "17:00" in txt
    assert "Nenhum" in cv.format_usuarios([])


def test_admin_comando_bloqueia_nao_admin(env, monkeypatch):
    store, _, _ = env
    monkeypatch.setattr(cv, "_store", lambda: store)
    inter = MagicMock()
    inter.user.guild_permissions = discord.Permissions()
    inter.response.is_done.return_value = False
    inter.response.send_message = AsyncMock()
    run(cv.admin_remover_command(inter, MagicMock(id=2)))
    assert store.get_usuario(2) is not None
    assert "administradores" in inter.response.send_message.await_args.args[0]


def test_admin_remove_cadastro(env, monkeypatch):
    store, _, _ = env
    monkeypatch.setattr(cv, "_store", lambda: store)
    inter = MagicMock()
    inter.user.guild_permissions = discord.Permissions(administrator=True)
    inter.response.send_message = AsyncMock()
    run(cv.admin_remover_command(inter, MagicMock(id=2)))
    assert store.get_usuario(2) is None


def test_registro_dos_comandos():
    tree = MagicMock()
    cv.register_chamados_commands(tree)
    cmds = {c.name: c for c in (call.args[0] for call in tree.add_command.call_args_list)}
    assert set(cmds) == {"chamados-admin", "chamado"}
    assert {c.name for c in cmds["chamados-admin"].commands} == {"cadastrar", "listar", "remover"}
    assert cmds["chamados-admin"].default_permissions.administrator
    param = next(p for p in cmds["chamado"].parameters if p.name == "tarefa")
    assert not param.required and param.autocomplete


# ---- abertura do chamado --------------------------------------------------------
def abrir(store, jira, **kw):
    base = dict(project="CH", solicitante_id=1, responsavel_id=2, tipo="bug", urgencia="alta",
                descricao="  Não consigo logar  ", tarefa="LOR-123", arquivos=[])
    base.update(kw)
    return run(cv.acao_abrir_chamado(store, jira, **base))


def test_abrir_com_tarefa_passa_labels_prioridade_e_vincula(env):
    store, _, _ = env
    jira = FakeChamadosJira()
    r = abrir(store, jira)
    criar = next(c for c in jira.calls if c[0] == "criar")
    assert criar[2] == "Bug · LOR-123 · Corrigir login"
    assert criar[3] == ["chamado-bug"] and criar[4] == "alta"
    assert ("vincular", "LOR-123", "CH-7") in jira.calls
    assert r.avisos == [] and r.descricao == "Não consigo logar"
    c = store.get_chamado(r.chamado.id)
    assert (c.tipo, c.urgencia, c.tarefa_relacionada) == ("Bug", "Alta", "LOR-123")


def test_abrir_sem_tarefa_nao_consulta_nem_vincula(env):
    store, _, _ = env
    jira = FakeChamadosJira()
    r = abrir(store, jira, tarefa=None, tipo="outro", urgencia="normal")
    assert not any(c[0] in ("obter", "vincular") for c in jira.calls)
    assert r.titulo == "Outro · Não consigo logar"
    assert next(c for c in jira.calls if c[0] == "criar")[4] == "normal"


def test_tarefa_inexistente_nao_cria_nada(env):
    store, _, _ = env
    jira = FakeChamadosJira(existentes=())
    with pytest.raises(cv.ChamadoErro) as e:
        abrir(store, jira, tarefa="LOR-999")
    assert e.value.msg == "Tarefa LOR-999 não encontrada no Jira."
    assert [c[0] for c in jira.calls] == ["obter"]
    assert store.get_chamado(2) is None  # só existe o chamado do fixture


def test_falha_no_vinculo_nao_desfaz(env):
    store, _, _ = env
    jira = FakeChamadosJira()
    jira.fail_link = True
    r = abrir(store, jira)
    assert r.chamado.jira_key == "CH-7" and "LOR-123" in r.avisos[0] and "Sem permissão" in r.avisos[0]


def test_anexos_vao_ao_jira_falha_avisa_e_grandes_sao_ignorados(env):
    store, _, _ = env
    jira = FakeChamadosJira()
    grande = b"x" * (cv.ANEXO_JIRA_MAX_BYTES + 1)
    r = abrir(store, jira, arquivos=[("a.png", b"1", "image/png"), ("big.zip", grande, "application/zip")])
    assert ("anexar", "CH-7", ["a.png"]) in jira.calls
    assert len(r.avisos) == 1 and "big.zip" in r.avisos[0]
    jira2 = FakeChamadosJira()
    jira2.fail_attach = True
    jira2.key = "CH-8"
    r2 = abrir(store, jira2, arquivos=[("a.png", b"1", "image/png")])
    assert r2.chamado is not None and "anexar" in r2.avisos[0] and "Jira fora do ar" in r2.avisos[0]


@pytest.mark.parametrize("kw", [dict(tipo="x"), dict(urgencia="x"), dict(descricao="   "),
                                dict(responsavel_id=99)])
def test_abrir_valida_entradas(env, kw):
    store, _, _ = env
    jira = FakeChamadosJira()
    with pytest.raises(cv.ChamadoErro):
        abrir(store, jira, **kw)
    assert jira.calls == []


def test_card_mostra_tipo_e_urgencia_no_titulo_e_na_linha():
    e = cv.build_card_embed(key="CH-1", url=None, solicitante_id=1, responsavel_id=2,
                            descricao="d", tarefa=None, tarefa_url=None, status_text="s",
                            tipo="Bug", urgencia="Alta")
    assert e.title == "CH-1 · Bug" and "Urgência Alta" in e.description



def test_modal_constroi_com_componentes_corretos():
    async def build():
        return cv.ChamadoModal(MagicMock(display_name="Joyce"), "LOR-123", "🔒 texto")
    m = run(build())
    assert len(m.children) == 5 and m.title == "Chamado para Joyce"
    assert [o.value for o in m.tipo.options] == [s for s, _ in cv.TIPOS]
    assert [o.value for o in m.urgencia.options if o.default] == ["normal"]
    assert m.descricao.required and not m.anexos.required and m.anexos.max_values == 5
    assert m.to_components()
