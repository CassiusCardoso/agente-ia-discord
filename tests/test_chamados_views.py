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

    def transicionar(self, key, cat):
        self.calls.append(("transicionar", key, cat))
        if self.fail_transition:
            raise JiraError("Jira fora do ar.")

    def registrar_worklog(self, key, inicio, seg, comentario=None):
        self.calls.append(("worklog", key, inicio, seg))
        if self.fail_worklog:
            raise JiraError("Jira fora do ar.")
        return "w1"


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
    assert cv.parse_custom_id(cv.build_chamado_id("pausar", 12)) == ("chamado", "pausar", 12)
    assert cv.parse_custom_id(cv.build_sessao_id("ajustar", 3)) == ("sessao", "ajustar", 3)
    assert cv.parse_custom_id(cv.build_aviso_id("continuar", 7)) == ("aviso", "continuar", 7)


@pytest.mark.parametrize("bad", ["", "chamado:x:1", "chamado:pausar:", "chamado:pausar:1:2",
                                 "sessao:iniciar:1", "aviso:confirmar:1", "jira:sprint:HOR"])
def test_custom_id_invalido(bad):
    assert cv.parse_custom_id(bad) is None


def test_build_id_invalido():
    with pytest.raises(ValueError):
        cv.build_chamado_id("apagar", 1)


def test_dynamic_items_casam_com_templates():
    for item, cid in ((cv.ChamadoButton, "chamado:retomar:5"), (cv.SessaoButton, "sessao:descartar:5"),
                      (cv.AvisoButton, "aviso:pausar:5")):
        assert item.__discord_ui_compiled_template__.fullmatch(cid)


# ---- formatação ---------------------------------------------------------------
def test_estado_botoes():
    assert cv.estado_botoes("aberto") == {"iniciar": True, "pausar": False, "retomar": False, "resolver": True}
    assert cv.estado_botoes("em_andamento")["pausar"] and not cv.estado_botoes("em_andamento")["iniciar"]
    assert cv.estado_botoes("pausado")["retomar"]
    assert not any(cv.estado_botoes("resolvido").values())


def test_panel_view_desabilita_o_que_nao_se_aplica(env):
    store, _, c = env
    view = cv.build_panel_view(c)
    by_id = {i.item.custom_id: i.item.disabled for i in view.children}
    assert by_id[f"chamado:iniciar:{c.id}"] is False
    assert by_id[f"chamado:pausar:{c.id}"] is True


def test_status_mostra_sessao_aberta_e_total(env):
    store, _, c = env
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    txt = cv.format_status(store.get_chamado(c.id), s, 0)
    assert "Em andamento desde" in txt and f"<t:{int(s.inicio.timestamp())}:R>" in txt
    assert "0min" in txt
    assert "2h05" in cv.format_status(c, None, 7500)


def test_format_pausa_e_enviada(env):
    store, _, c = env
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    p = store.pausar_sessao(s.id, sp(13, 16, 5))
    assert cv.format_pausa(p) == "<@2> pausou — **2h05** serão registradas"
    a = store.pausar_sessao(store.iniciar_sessao(c.id, 2, sp(14, 9)).id, sp(14, 10), auto=True)
    assert "automaticamente" in cv.format_pausa(a)


def test_set_status_field_substitui_e_cria():
    e = cv.build_panel_embed(key="CH-1", titulo="t", url=None, solicitante_id=1, responsavel_id=2,
                             descricao="d", tarefa="LOR-1", tarefa_url="http://x", status_text="a")
    cv.set_status_field(e, "novo")
    assert [f.value for f in e.fields if f.name == "Status"] == ["novo"]
    e2 = discord.Embed()
    cv.set_status_field(e2, "x")
    assert e2.fields[0].name == "Status"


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


def test_confirmar_envia_worklog_e_falha_mantem_pendente(env):
    store, jira, c = env
    run(cv.acao_iniciar(store, lambda: jira, c.id, 2, sp(13, 14)))
    p = cv.acao_pausar(store, c.id, 2, sp(13, 16, 5))
    jira.fail_worklog = True
    with pytest.raises(cv.ChamadoErro) as e:
        run(cv.acao_confirmar(store, lambda: jira, p.id, 2, 3600))
    assert "Jira fora do ar" in e.value.msg
    assert store.get_sessao(p.id).status == "pendente"
    jira.fail_worklog = False
    with pytest.raises(cv.ChamadoErro):  # outra pessoa não confirma
        run(cv.acao_confirmar(store, lambda: jira, p.id, 1))
    s = run(cv.acao_confirmar(store, lambda: jira, p.id, 2))  # reusa a duração ajustada (1h)
    assert s.status == "enviada" and s.duracao_confirmada_seg == 3600
    assert jira.calls[-1][:2] == ("worklog", "CH-1") and jira.calls[-1][3] == 3600
    assert store.total_segundos_enviados(c.id) == 3600
    with pytest.raises(cv.ChamadoErro):
        run(cv.acao_confirmar(store, lambda: jira, p.id, 2))


def test_clique_duplo_em_confirmar_gera_um_so_worklog(env):
    store, jira, c = env
    run(cv.acao_iniciar(store, lambda: jira, c.id, 2, sp(13, 14)))
    p = cv.acao_pausar(store, c.id, 2, sp(13, 15))
    original = jira.registrar_worklog

    def lento(*args):
        import time
        time.sleep(0.2)
        return original(*args)

    jira.registrar_worklog = lento

    async def dois_cliques():
        return await asyncio.gather(
            cv.acao_confirmar(store, lambda: jira, p.id, 2),
            cv.acao_confirmar(store, lambda: jira, p.id, 2),
            return_exceptions=True,
        )

    r = run(dois_cliques())
    assert sum(isinstance(x, cv.ChamadoErro) for x in r) == 1
    assert [call[0] for call in jira.calls].count("worklog") == 1
    assert store.get_sessao(p.id).status == "enviada"
    assert p.id not in cv._ENVIANDO


def test_descartar_so_dono(env):
    store, jira, c = env
    run(cv.acao_iniciar(store, lambda: jira, c.id, 2, sp(13, 14)))
    p = cv.acao_pausar(store, c.id, 2, sp(13, 15))
    with pytest.raises(cv.ChamadoErro):
        cv.acao_descartar(store, p.id, 1)
    assert cv.acao_descartar(store, p.id, 2).status == "descartada"


def test_resolver_pausa_sessao_aberta_e_avisa_pendentes(env):
    store, jira, c = env
    run(cv.acao_iniciar(store, lambda: jira, c.id, 2, sp(13, 14)))
    with pytest.raises(cv.ChamadoErro):
        run(cv.acao_resolver(store, lambda: jira, c.id, 1, sp(13, 15)))
    r = run(cv.acao_resolver(store, lambda: jira, c.id, 2, sp(13, 15)))
    assert r.sessao_pausada is not None and r.pendentes == 1 and r.erro_jira is None
    assert r.chamado.status == "resolvido"
    assert ("transicionar", "CH-1", "done") in jira.calls
    msg = cv.format_resolvido(r.chamado, r.total_seg, r.pendentes)
    assert "<@1>" in msg and "<@2>" in msg and "aguardando confirmação" in msg


def test_resolver_falha_jira_nao_resolve(env):
    store, jira, c = env
    jira.fail_transition = True
    r = run(cv.acao_resolver(store, lambda: jira, c.id, 2, sp(13, 15)))
    assert r.erro_jira and store.get_chamado(c.id).status != "resolvido"


def test_continuar_e_pausar_no_corte(env):
    store, jira, c = env
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    with pytest.raises(cv.ChamadoErro):
        run(cv.acao_continuar(store, s.id, 1, sp(13, 17, 1)))
    n = run(cv.acao_continuar(store, s.id, 2, sp(13, 17, 1)))
    assert n.corte == sp(13, 19, 1)
    p = cv.acao_pausar_no_corte(store, s.id, 2)
    assert p.fim == n.corte
    with pytest.raises(cv.ChamadoErro):
        cv.acao_pausar_no_corte(store, s.id, 2)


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


# ---- loop de corte ------------------------------------------------------------
def test_processar_cortes(env):
    store, jira, c = env
    store.upsert_usuario(3, "acc3", "Ana")
    c2 = store.criar_chamado("CH-2", 1, "Outro", responsavel_id=3, thread_id=600)
    s_aviso = store.iniciar_sessao(c.id, 2, sp(13, 14))   # corte 17:00
    s_auto = store.iniciar_sessao(c2.id, 3, sp(13, 9))    # corte 17:00 também
    store.marcar_avisada(s_auto.id, sp(13, 16, 30))       # aviso já passou da graça (30 min)
    avisos, autos = [], []

    async def av(s): avisos.append(s.id)
    async def au(s): autos.append(s)

    assert run(cv.processar_cortes(store, sp(13, 16, 59), av, au)) == (0, 0)
    assert run(cv.processar_cortes(store, sp(13, 17, 10), av, au)) == (1, 1)
    assert avisos == [s_aviso.id] and autos[0].id == s_auto.id
    pausada = store.get_sessao(s_auto.id)
    assert pausada.status == "pendente" and pausada.auto_pausada and pausada.fim == sp(13, 17)
    assert store.get_sessao(s_aviso.id).aviso_em is not None
    # não reavisa
    avisos.clear()
    assert run(cv.processar_cortes(store, sp(13, 17, 20), av, au)) == (0, 0)


def test_processar_cortes_uma_falha_nao_para_o_loop(env):
    store, jira, c = env
    store.upsert_usuario(3, "acc3", "Ana")
    c2 = store.criar_chamado("CH-2", 1, "Outro", responsavel_id=3, thread_id=600)
    s1 = store.iniciar_sessao(c.id, 2, sp(13, 14))
    s2 = store.iniciar_sessao(c2.id, 3, sp(13, 14))
    ok = []

    async def av(s):
        if s.id == s1.id:
            raise RuntimeError("tópico apagado")
        ok.append(s.id)

    async def au(s): pass

    assert run(cv.processar_cortes(store, sp(13, 17, 5), av, au)) == (1, 0)
    assert ok == [s2.id]
    assert store.get_sessao(s1.id).aviso_em is None  # tenta de novo no próximo ciclo


def test_auto_pausa_sem_aviso_usa_corte_como_fim(env):
    store, jira, c = env
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    au = []

    async def noop(s): pass
    async def grava(s): au.append(s)

    # bot ficou fora: já passou corte + 30min sem aviso registrado
    assert run(cv.processar_cortes(store, sp(13, 18, 0), noop, grava)) == (0, 1)
    assert au[0].fim == sp(13, 17)


def test_runner_envia_aviso_com_botoes(env, monkeypatch):
    store, jira, c = env
    monkeypatch.setattr(cv, "_store", lambda: store)
    s = store.iniciar_sessao(c.id, 2, sp(13, 14))
    thread = MagicMock(archived=True)
    thread.edit = AsyncMock()
    thread.send = AsyncMock()
    bot = MagicMock()
    bot.get_channel.return_value = thread
    runner = cv.CortesRunner(bot)
    run(runner.enviar_aviso(s))
    thread.edit.assert_awaited_once_with(archived=False)
    kw = thread.send.await_args.kwargs
    assert "já passou do seu horário de saída (17:00)" in kw["content"] and "<@2>" in kw["content"]
    assert {i.item.custom_id for i in kw["view"].children} == {f"aviso:continuar:{s.id}", f"aviso:pausar:{s.id}"}
    assert "Pausar às 17:00" in [i.item.label for i in kw["view"].children]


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


def test_embed_do_painel_mostra_tipo_e_urgencia():
    e = cv.build_panel_embed(key="CH-1", titulo="t", url=None, solicitante_id=1, responsavel_id=2,
                             descricao="d", tarefa=None, tarefa_url=None, status_text="s",
                             tipo="Bug", urgencia="Alta")
    campos = {f.name: f.value for f in e.fields}
    assert campos["Tipo"] == "Bug" and campos["Urgência"] == "Alta"


def test_modal_constroi_com_componentes_corretos():
    async def build():
        return cv.ChamadoModal(MagicMock(display_name="Joyce"), "LOR-123", "🔒 texto")
    m = run(build())
    assert len(m.children) == 5 and m.title == "Chamado para Joyce"
    assert [o.value for o in m.tipo.options] == [s for s, _ in cv.TIPOS]
    assert [o.value for o in m.urgencia.options if o.default] == ["normal"]
    assert m.descricao.required and not m.anexos.required and m.anexos.max_values == 5
    assert m.to_components()
