import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from src.bot import chamados_views as cv
from src.integrations.chamados.store import ChamadosStore
from src.integrations.jira_client import JiraError, JiraProject, SprintInfo

UTC = timezone.utc


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def agora():
    return datetime(2026, 10, 13, 15, 0, tzinfo=UTC)


class FakeJira:
    def __init__(self):
        self.calls = []
        self.fail_transition = False

    def transicionar(self, key, cat):
        self.calls.append(("transicionar", key, cat))
        if self.fail_transition:
            raise JiraError("Jira fora do ar.")


class FakeChamadosJira:
    base_url = "http://j"

    def __init__(self, sprint=SprintInfo("Sprint 1", None, None, [], id=42)):
        self.sprint = sprint
        self.calls = []
        self.fail_attach = False
        self.fail_mover = False
        self.key = "CH-7"

    def listar_projetos(self):
        return [JiraProject("LOR", "Lab Um"), JiraProject("HOR", "Horas")]

    def criar_chamado(self, project, titulo, descricao, resp, sol, sol_nome, labels=None):
        self.calls.append(("criar", project, titulo, labels))
        return MagicMock(key=self.key, url=f"http://j/browse/{self.key}")

    def sprint_ativa(self, project):
        self.calls.append(("sprint_ativa", project))
        return self.sprint

    def mover_para_sprint(self, sprint_id, key):
        self.calls.append(("mover", sprint_id, key))
        if self.fail_mover:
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
    store.upsert_usuario(2, "acc2", "Joyce")
    c = store.criar_chamado("CH-1", 1, "Ajuda", responsavel_id=2, thread_id=500)
    return store, FakeJira(), c


# ---- custom_id ----------------------------------------------------------------
def test_build_chamado_id():
    assert cv.build_chamado_id("resolver", 12) == "chamado:resolver:12"
    for ruim in ("alternar", "pausar", "apagar"):  # cronômetro removido: só 'resolver'
        with pytest.raises(ValueError):
            cv.build_chamado_id(ruim, 1)


def test_dynamic_items_casam_com_templates():
    for item, cid in ((cv.ChamadoButton, "chamado:resolver:5"),
                      (cv.ChamadoButton, "chamado:alternar:5"),
                      (cv.ChamadoButton, "chamado:retomar:5"),
                      (cv.LegadoButton, "sessao:descartar:5"),
                      (cv.LegadoButton, "aviso:pausar:5")):
        assert item.__discord_ui_compiled_template__.fullmatch(cid)
    assert not cv.ChamadoButton.__discord_ui_compiled_template__.fullmatch("chamado:x:1")
    assert cv.DYNAMIC_ITEMS == (cv.ChamadoButton, cv.LegadoButton)


# ---- formatação do card ---------------------------------------------------------
def test_card_view_so_tem_resolver_e_resolvido_fica_sem_botoes(env):
    store, _, c = env
    v = cv.build_card_view(c)
    assert [(i.item.custom_id, i.item.label) for i in v.children] == [
        (f"chamado:resolver:{c.id}", "✅ Resolver")]
    assert cv.build_card_view(store.atualizar_status(c.id, "resolvido")) is None


def test_format_estado(env):
    store, _, c = env
    assert cv.format_estado(c) == "🆕 Aberto"
    assert cv.format_estado(store.atualizar_status(c.id, "resolvido")) == "✅ Resolvido por <@2>"


def test_card_embed_compacto_e_cores():
    e = cv.build_card_embed(key="CH-7", url="http://j/CH-7", titulo="Ajuda no deploy",
                            solicitante_id=1, responsavel_id=2, descricao="x " * 400,
                            projeto="Lab Um", destino="Sprint ativa",
                            status_text="🆕 Aberto")
    assert e.title == "CH-7 · Ajuda no deploy" and e.url == "http://j/CH-7"
    l1, quote, vazio, estado = e.description.split("\n")
    assert l1 == "<@1> → <@2> · Projeto Lab Um · Sprint ativa"
    assert quote.startswith("> x x") and quote.endswith("…") and len(quote) <= 305
    assert vazio == "" and estado == "🆕 Aberto" and not e.fields
    assert e.colour.value == 0x2563EB
    cv.atualizar_embed_card(e, "✅ Resolvido por <@2>", "resolvido")
    assert e.description.endswith("\n\n✅ Resolvido por <@2>") and e.colour.value == 0x16A34A
    assert "Urgência" not in e.description and "Tarefa" not in e.description


def test_atualizar_embed_card_antigo_usa_campo_status():
    e = discord.Embed(description="desc")
    e.add_field(name="Status", value="velho")
    cv.atualizar_embed_card(e, "novo", "aberto")
    assert [f.value for f in e.fields] == ["novo"] and e.description == "desc"
    assert e.colour.value == 0x2563EB


def test_format_resolvido_so_menciona_o_solicitante(env):
    _, _, c = env
    txt = cv.format_resolvido(c, "Joyce <@&123456789012345678> @everyone")
    assert txt.startswith("<@1> ✅ Resolvido por Joyce")
    assert "<@&123456789012345678>" not in txt and "@everyone" not in txt
    assert "Total" not in txt


def test_thread_name_limita_100():
    assert len(cv.thread_name("CH-1", "x" * 300)) == 100
    assert cv.thread_name("CH-1", "a\n b").startswith("CH-1 · a b")


def test_verificar_vinculos(env):
    store, _, _ = env
    assert cv.verificar_vinculos(store, 1, 2)[2] is None
    erro = cv.verificar_vinculos(store, 1, 99)[2]
    assert "<@99>" in erro and "<@1>" not in erro and "administrador" in erro and "/vincular-jira" not in erro


# ---- resolver ---------------------------------------------------------------------
def test_resolver_so_responsavel(env):
    store, jira, c = env
    with pytest.raises(cv.ChamadoErro):
        run(cv.acao_resolver(store, lambda: jira, c.id, 1, agora()))
    assert jira.calls == [] and store.get_chamado(c.id).status == "aberto"


def test_resolver_move_para_concluido_no_jira(env):
    store, jira, c = env
    r = run(cv.acao_resolver(store, lambda: jira, c.id, 2, agora()))
    assert r.erro_jira is None and r.chamado.status == "resolvido"
    assert jira.calls == [("transicionar", "CH-1", "done")]
    with pytest.raises(cv.ChamadoErro):  # segunda vez: já resolvido
        run(cv.acao_resolver(store, lambda: jira, c.id, 2, agora()))


def test_resolver_falha_jira_nao_resolve(env):
    store, jira, c = env
    jira.fail_transition = True
    r = run(cv.acao_resolver(store, lambda: jira, c.id, 2, agora()))
    assert r.erro_jira and store.get_chamado(c.id).status == "aberto"


def test_resolver_clique_duplo_transiciona_uma_vez(env):
    store, _, c = env
    entrou, liberar = asyncio.Event(), asyncio.Event()
    chamadas = []

    class JiraLento:
        def transicionar(self, key, cat):
            chamadas.append(key)

    async def go():
        async def lento(*a, **kw):
            entrou.set()
            await liberar.wait()
            return JiraLento().transicionar(*a[1:])

        orig = cv.asyncio.to_thread
        cv.asyncio.to_thread = lento
        try:
            t1 = asyncio.ensure_future(cv.acao_resolver(store, JiraLento, c.id, 2, agora()))
            await entrou.wait()
            with pytest.raises(cv.ChamadoErro):
                await cv.acao_resolver(store, JiraLento, c.id, 2, agora())
            liberar.set()
            await t1
        finally:
            cv.asyncio.to_thread = orig

    run(go())
    assert chamadas == ["CH-1"]


def test_criar_chamado_jira_cria_so_com_label():
    jira = MagicMock()
    jira.criar_chamado.return_value = MagicMock(key="CH-9", url="http://j/CH-9")
    sol = MagicMock(jira_account_id="a", jira_nome="N")
    resp = MagicMock(jira_account_id="b")
    issue = run(cv.criar_chamado_jira(jira, "CH", "t", "d", resp, sol, labels=["chamado"]))
    assert issue.key == "CH-9"
    jira.criar_chamado.assert_called_once_with("CH", "t", "d", "b", "a", "N", labels=["chamado"])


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
    embed = cv.build_card_embed(key="CH-1", url=None, titulo="t", solicitante_id=1, responsavel_id=2,
                                descricao="d", projeto="P", destino="Backlog",
                                status_text="🆕 Aberto")
    msg = MagicMock(embeds=[embed])
    msg.edit = AsyncMock()
    pai = MagicMock()
    pai.fetch_message = AsyncMock(return_value=msg)
    client = MagicMock()
    thread = MagicMock()
    thread.parent = pai
    client.get_channel.return_value = thread
    run(cv.refresh_panel(client, c.id))
    kw = msg.edit.await_args.kwargs
    assert kw["embed"].description.endswith("\n\n🆕 Aberto") and kw["embed"].colour.value == 0x2563EB
    assert [b.item.label for b in kw["view"].children] == ["✅ Resolver"]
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


def card_embed(status_text="🆕 Aberto"):
    return cv.build_card_embed(key="CH-1", url=None, titulo="t", solicitante_id=1, responsavel_id=2,
                               descricao="d", projeto="P", destino="Backlog",
                               status_text=status_text)


@pytest.fixture
def hnd(env, monkeypatch):
    store, jira, c = env
    monkeypatch.setattr(cv, "_store", lambda: store)
    monkeypatch.setattr(cv, "_jira", lambda: jira)
    monkeypatch.setattr(cv, "_agora", agora)
    store.vincular_thread(c.id, 900, 900)
    return store, jira, c


def test_handler_botao_de_outra_pessoa_e_recusado_antes_do_defer(hnd):
    store, jira, c = hnd
    i = fake_interaction(1, card_embed())
    with pytest.raises(cv.ChamadoErro):
        run(cv.handle_chamado(i, c.id))
    i.response.defer.assert_not_awaited()


def test_handler_resolver_uma_unica_mensagem_com_uma_mencao(hnd):
    store, jira, c = hnd
    thread = MagicMock(archived=False)
    thread.send = AsyncMock()
    i = fake_interaction(2, card_embed())
    i.client.get_channel.return_value = thread
    run(cv.handle_chamado(i, c.id))
    assert store.get_chamado(c.id).status == "resolvido"
    # card sem botões
    assert i.edit_original_response.await_args.kwargs["view"] is None
    assert i.edit_original_response.await_args.kwargs["embed"].colour.value == 0x16A34A
    # uma só mensagem pública, no tópico, mencionando só o solicitante
    thread.send.assert_awaited_once()
    assert thread.send.await_args.args[0] == "<@1> ✅ Resolvido por Joyce"
    am = thread.send.await_args.kwargs["allowed_mentions"]
    assert [u.id for u in am.users] == [1] and am.roles is False and am.everyone is False
    i.channel.send.assert_not_called()
    i.followup.send.assert_not_awaited()


def test_handler_resolver_falha_no_jira_mantem_aberto_sem_aviso_publico(hnd):
    store, jira, c = hnd
    jira.fail_transition = True
    thread = MagicMock(archived=False)
    thread.send = AsyncMock()
    i = fake_interaction(2, card_embed())
    i.client.get_channel.return_value = thread
    run(cv.handle_chamado(i, c.id))
    assert store.get_chamado(c.id).status == "aberto"
    thread.send.assert_not_awaited()
    assert "O chamado continua aberto" in i.followup.send.await_args.args[0]


# ---- botões de cards e mensagens antigas -------------------------------------------------
@pytest.mark.parametrize("acao", ["alternar", "iniciar", "pausar", "retomar"])
def test_botao_antigo_do_cronometro_atualiza_card_e_avisa(hnd, acao):
    store, jira, c = hnd
    i = fake_interaction(2, card_embed("⏱ Em andamento · Registrado: 0min"))
    run(cv.ChamadoButton(acao, c.id).callback(i))
    kw = i.edit_original_response.await_args.kwargs
    assert kw["embed"].description.endswith("\n\n🆕 Aberto")
    assert [b.item.label for b in kw["view"].children] == ["✅ Resolver"]
    assert i.followup.send.await_args.args[0] == cv.MSG_CRONOMETRO_REMOVIDO
    assert jira.calls == [] and store.get_chamado(c.id).status == "aberto"


@pytest.mark.parametrize("cid", ["sessao:confirmar:5", "sessao:ajustar:5", "aviso:continuar:5"])
def test_botoes_antigos_de_sessao_e_aviso_mandam_usar_o_card(hnd, cid):
    m = cv.LegadoButton.__discord_ui_compiled_template__.fullmatch(cid)
    item = run(cv.LegadoButton.from_custom_id(None, None, m))
    assert item.item.custom_id == cid
    i = fake_interaction(2)
    run(item.callback(i))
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
def test_cortar_palavra():
    assert cv.cortar_palavra("a  b\nc", 10) == "a b c"
    assert cv.cortar_palavra("aaaa bbbb cccc", 9) == "aaaa bbbb…"
    assert cv.cortar_palavra("aaaa bbbb cccc", 6) == "aaaa…"


def test_validar_pre_modal(env):
    store, _, _ = env
    cv.validar_pre_modal(store, 1, 2, False)
    for args in [(1, 2, True), (1, 1, False), (1, 99, False)]:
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
    assert "<@1>" in txt and "Joyce" in txt and "saída" not in txt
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
    cadastrar = next(c for c in cmds["chamados-admin"].commands if c.name == "cadastrar")
    assert [p.name for p in cadastrar.parameters] == ["membro", "email"]
    assert [p.name for p in cmds["chamado"].parameters] == ["responsavel"]


# ---- abertura do chamado --------------------------------------------------------
def abrir(store, jira, **kw):
    base = dict(solicitante_id=1, responsavel_id=2, titulo="  Login  quebrado ",
                descricao="  Não consigo logar  ", projeto="LOR", destino="backlog", arquivos=[])
    base.update(kw)
    return run(cv.acao_abrir_chamado(store, jira, **base))


def test_abrir_backlog_cria_no_projeto_com_label_e_nao_chama_sprint(env):
    store, _, _ = env
    jira = FakeChamadosJira()
    r = abrir(store, jira)
    assert ("criar", "LOR", "Login quebrado", ["chamado"]) in jira.calls
    assert not any(c[0] in ("sprint_ativa", "mover") for c in jira.calls)
    assert r.avisos == [] and r.descricao == "Não consigo logar" and r.titulo == "Login quebrado"
    assert (r.projeto_nome, r.destino_label) == ("Lab Um", "Backlog")
    c = store.get_chamado(r.chamado.id)
    assert (c.titulo, c.tipo, c.urgencia, c.tarefa_relacionada) == ("Login quebrado", None, None, None)


def test_abrir_sprint_ativa_move_a_issue(env):
    store, _, _ = env
    jira = FakeChamadosJira()
    r = abrir(store, jira, destino="sprint")
    assert ("sprint_ativa", "LOR") in jira.calls and ("mover", 42, "CH-7") in jira.calls
    assert r.avisos == [] and r.destino_label == "Sprint ativa"


def test_abrir_sprint_sem_sprint_ativa_fica_no_backlog_com_aviso(env):
    store, _, _ = env
    jira = FakeChamadosJira(sprint=None)
    r = abrir(store, jira, destino="sprint")
    assert r.chamado is not None and not any(c[0] == "mover" for c in jira.calls)
    assert r.avisos[0].startswith("⚠️") and "sprint" in r.avisos[0].lower()
    assert r.destino_label == "Backlog"


def test_abrir_sprint_falha_ao_mover_fica_no_backlog_com_aviso(env):
    store, _, _ = env
    jira = FakeChamadosJira()
    jira.fail_mover = True
    r = abrir(store, jira, destino="sprint")
    assert r.chamado.jira_key == "CH-7" and r.avisos[0].startswith("⚠️")
    assert r.destino_label == "Backlog"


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


@pytest.mark.parametrize("kw", [dict(titulo="   "), dict(descricao="   "), dict(projeto=""),
                                dict(destino="x"), dict(responsavel_id=99)])
def test_abrir_valida_entradas(env, kw):
    store, _, _ = env
    jira = FakeChamadosJira()
    with pytest.raises(cv.ChamadoErro):
        abrir(store, jira, **kw)
    assert jira.calls == []


def test_modal_tem_os_5_campos_e_destino_padrao_backlog():
    async def build():
        return cv.ChamadoModal(MagicMock(display_name="Joyce"),
                               [JiraProject("LOR", "Lab Um"), JiraProject("HOR", "Horas")])
    m = run(build())
    assert len(m.children) == 5 and m.title == "Chamado para Joyce"
    assert m.titulo.required and m.titulo.max_length == cv.TITULO_MAX
    assert m.descricao.required and not m.anexos.required and m.anexos.max_values == 5
    assert [(o.label, o.value) for o in m.projeto.options] == [("Lab Um", "LOR"), ("Horas", "HOR")]
    assert m.projeto.required and not any(o.default for o in m.projeto.options)
    assert [o.value for o in m.destino.options] == ["backlog", "sprint"]
    assert [o.value for o in m.destino.options if o.default] == ["backlog"]
    assert m.to_components()


def test_modal_limita_a_25_projetos():
    async def build():
        return cv.ChamadoModal(MagicMock(display_name="J"),
                               [JiraProject(f"P{i}", f"Proj {i}") for i in range(30)])
    assert len(run(build()).projeto.options) == 25


def test_aquecer_projetos_chama_listar_e_tolera_falha(monkeypatch):
    jira = MagicMock()
    monkeypatch.setattr(cv, "_jira", lambda: jira)
    cv.aquecer_projetos()
    jira.listar_projetos.assert_called_once()
    jira.listar_projetos.side_effect = JiraError("fora")
    cv.aquecer_projetos()  # não levanta
