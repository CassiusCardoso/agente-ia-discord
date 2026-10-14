"""Chamados no Discord: /chamados-admin, /chamado, painel de controle e cronômetro.

Regras de produto:
- Nada de DM: tudo é público no tópico do chamado, notificando por menção (@).
- O cronômetro não conta segundos: só timestamps no store. O tempo "correndo" usa
  timestamps nativos do Discord (``<t:UNIX:R>``); nenhuma mensagem é editada em loop.
- Botões são ``discord.ui.DynamicItem`` com o id no ``custom_id`` (sobrevivem a restart).

Organização:
- Funções PURAS de custom_id/formatação (testáveis sem Discord).
- Núcleo assíncrono (``acao_*``, ``processar_cortes``...) que recebe store/jira como
  parâmetros e levanta ``ChamadoErro`` com mensagem segura para o usuário.
- Camada Discord (componentes, modais, comandos, loop de corte).
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

import discord
from discord import app_commands
from discord.ext import tasks

from src.config import settings
from src.integrations.chamados import timer
from src.integrations.chamados.store import (
    Chamado,
    Sessao,
    SessaoJaAberta,
    TransicaoInvalida,
    get_chamados_store,
)

try:
    from src.integrations.jira_client import JiraError, get_jira_client
except ModuleNotFoundError as _exc:  # pragma: no cover
    if _exc.name not in ("src.integrations", "src.integrations.jira_client"):
        raise

    class JiraError(Exception):  # type: ignore[no-redef]
        def __init__(self, reason: str = "Jira indisponível."):
            super().__init__(reason)
            self.reason = reason

    def get_jira_client():  # type: ignore[no-redef]
        raise JiraError("Integração com o Jira não disponível.")


logger = logging.getLogger(__name__)

GENERIC_ERROR = "Algo deu errado. Tente novamente em instantes."
TITULO_MAX = 100
DESCRICAO_MAX = 3000
EMBED_DESC_MAX = 3500
ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{0,9}-\d+$")
ALLOWED_USERS = discord.AllowedMentions(users=True, roles=False, everyone=False)
COR_CHAMADO = 0x2563EB
AUTOCOMPLETE_TIMEOUT = 2.5
MAX_ANEXOS = 5
ANEXO_JIRA_MAX_BYTES = 10 * 1024 * 1024
TIPOS = [("duvida-tecnica", "Dúvida técnica"), ("revisao-de-codigo", "Revisão de código"),
         ("pair-programming", "Pair programming"), ("ambiente-acesso", "Ambiente/acesso"),
         ("bug", "Bug"), ("outro", "Outro")]
URGENCIAS = [("baixa", "Baixa"), ("normal", "Normal"), ("alta", "Alta")]
URGENCIA_PADRAO = "normal"
TIPO_LABEL = dict(TIPOS)
URGENCIA_LABEL = dict(URGENCIAS)

CHAMADO_ACOES = ("iniciar", "pausar", "retomar", "resolver")
SESSAO_ACOES = ("confirmar", "ajustar", "descartar")
AVISO_ACOES = ("continuar", "pausar")
CHAMADO_TEMPLATE = r"chamado:(?P<acao>iniciar|pausar|retomar|resolver):(?P<id>[0-9]{1,12})"
SESSAO_TEMPLATE = r"sessao:(?P<acao>confirmar|ajustar|descartar):(?P<id>[0-9]{1,12})"
AVISO_TEMPLATE = r"aviso:(?P<acao>continuar|pausar):(?P<id>[0-9]{1,12})"

# Sessões com worklog em envio ao Jira (o bot roda em um único processo).
_ENVIANDO: set[int] = set()


class ChamadoErro(Exception):
    """Erro de regra/validação com mensagem segura para exibir (ephemeral)."""

    def __init__(self, msg: str):
        super().__init__(msg)
        self.msg = msg


# --------------------------------------------------------------------------
# Dependências (monkeypatch-áveis nos testes)
# --------------------------------------------------------------------------
def _store():
    return get_chamados_store()


def _jira():
    return get_jira_client()


def _agora() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# custom_id: build / parse (puro)
# --------------------------------------------------------------------------
def build_chamado_id(acao: str, chamado_id: int) -> str:
    if acao not in CHAMADO_ACOES or chamado_id < 0:
        raise ValueError("custom_id de chamado inválido")
    return f"chamado:{acao}:{chamado_id}"


def build_sessao_id(acao: str, sessao_id: int) -> str:
    if acao not in SESSAO_ACOES or sessao_id < 0:
        raise ValueError("custom_id de sessão inválido")
    return f"sessao:{acao}:{sessao_id}"


def build_aviso_id(acao: str, sessao_id: int) -> str:
    if acao not in AVISO_ACOES or sessao_id < 0:
        raise ValueError("custom_id de aviso inválido")
    return f"aviso:{acao}:{sessao_id}"


def parse_custom_id(custom_id: str) -> Optional[tuple[str, str, int]]:
    """'chamado:pausar:12' -> ('chamado', 'pausar', 12); None se inválido."""
    if not isinstance(custom_id, str) or len(custom_id) > 100:
        return None
    for grupo, tpl in (("chamado", CHAMADO_TEMPLATE), ("sessao", SESSAO_TEMPLATE),
                       ("aviso", AVISO_TEMPLATE)):
        m = re.fullmatch(tpl, custom_id)
        if m:
            return grupo, m["acao"], int(m["id"])
    return None


# --------------------------------------------------------------------------
# Formatação (pura)
# --------------------------------------------------------------------------
def ts(dt: datetime, fmt: str = "t") -> str:
    """Timestamp nativo do Discord (renderizado no fuso de quem lê)."""
    return f"<t:{int(dt.timestamp())}:{fmt}>"


def hhmm(dt: datetime) -> str:
    return dt.astimezone(timer.TZ).strftime("%H:%M")


def mention(user_id: Optional[int]) -> str:
    return f"<@{user_id}>" if user_id else "—"


def thread_name(key: str, titulo: str) -> str:
    titulo = " ".join((titulo or "").split())
    return f"{key} · {titulo}"[:100]


def normalizar_tarefa(texto: str) -> Optional[str]:
    """'' -> None; 'lor-123' -> 'LOR-123'; ValueError se inválida."""
    t = (texto or "").strip().upper()
    if not t:
        return None
    if not ISSUE_KEY_RE.match(t):
        raise ValueError("Tarefa relacionada inválida. Use o formato LOR-123.")
    return t


def estado_botoes(status: str) -> dict[str, bool]:
    """Quais botões do painel ficam habilitados em cada status do chamado."""
    habilitados = {
        "aberto": {"iniciar", "resolver"},
        "em_andamento": {"pausar", "resolver"},
        "pausado": {"retomar", "resolver"},
        "resolvido": set(),
    }.get(status, set())
    return {a: a in habilitados for a in CHAMADO_ACOES}


def format_status(chamado: Chamado, sessao_aberta: Optional[Sessao], total_seg: int) -> str:
    if chamado.status == "resolvido":
        linha = "✅ Resolvido"
        if chamado.resolvido_em:
            linha += f" em {ts(chamado.resolvido_em, 'f')}"
    elif sessao_aberta:
        linha = (f"⏱ Em andamento desde {ts(sessao_aberta.inicio, 't')} "
                 f"({ts(sessao_aberta.inicio, 'R')})")
    elif chamado.status == "pausado":
        linha = "⏸ Pausado"
    elif chamado.status == "em_andamento":
        linha = "⏱ Em andamento"
    else:
        linha = "🆕 Aguardando início"
    return f"{linha}\nRegistrado no Jira: **{timer.formatar_duracao(total_seg)}**"


def build_panel_embed(*, key: str, titulo: str, url: Optional[str], solicitante_id: int,
                      responsavel_id: int, descricao: str, tarefa: Optional[str],
                      tarefa_url: Optional[str], status_text: str,
                      tipo: Optional[str] = None, urgencia: Optional[str] = None) -> discord.Embed:
    embed = discord.Embed(
        title=f"{key} · {titulo}"[:256], url=url or None,
        description=(descricao or "")[:EMBED_DESC_MAX], color=COR_CHAMADO,
    )
    embed.add_field(name="Solicitante", value=mention(solicitante_id), inline=True)
    embed.add_field(name="Responsável", value=mention(responsavel_id), inline=True)
    if tipo:
        embed.add_field(name="Tipo", value=tipo, inline=True)
    if urgencia:
        embed.add_field(name="Urgência", value=urgencia, inline=True)
    if tarefa:
        embed.add_field(name="Tarefa relacionada",
                        value=f"[{tarefa}]({tarefa_url})" if tarefa_url else tarefa, inline=True)
    if url:
        embed.add_field(name="Jira", value=f"[{key}]({url})", inline=True)
    embed.add_field(name="Status", value=status_text[:1024], inline=False)
    return embed


def set_status_field(embed: discord.Embed, status_text: str) -> discord.Embed:
    """Atualiza (ou cria) o campo 'Status' do embed do painel."""
    for i, f in enumerate(embed.fields):
        if f.name == "Status":
            embed.set_field_at(i, name="Status", value=status_text[:1024], inline=False)
            return embed
    embed.add_field(name="Status", value=status_text[:1024], inline=False)
    return embed


def duracao_proposta(sessao: Sessao) -> int:
    """Duração sugerida: a já ajustada, ou a bruta (fim - início) limitada a [60s, 16h]."""
    if sessao.duracao_confirmada_seg:
        return sessao.duracao_confirmada_seg
    return min(max(sessao.duracao_seg or 0, 60), timer.DURACAO_MAXIMA_SEG)


def format_pausa(sessao: Sessao) -> str:
    dur = timer.formatar_duracao(duracao_proposta(sessao))
    quem = mention(sessao.discord_id)
    if sessao.auto_pausada:
        fim = hhmm(sessao.fim) if sessao.fim else "?"
        return (f"{quem} foi pausado automaticamente às {fim} (sem resposta ao aviso) — "
                f"**{dur}** serão registradas. Confirme, ajuste ou descarte:")
    return f"{quem} pausou — **{dur}** serão registradas"


def format_enviada(sessao: Sessao) -> str:
    dur = timer.formatar_duracao(sessao.duracao_confirmada_seg or 0)
    return (f"{mention(sessao.discord_id)} — **{dur}** registradas no Jira ✅ "
            f"(início {ts(sessao.inicio, 't')})")


def format_descartada(sessao: Sessao) -> str:
    dur = timer.formatar_duracao(duracao_proposta(sessao))
    return f"{mention(sessao.discord_id)} — sessão de {dur} descartada (não registrada no Jira)."


def format_aviso(sessao: Sessao) -> str:
    return (f"{mention(sessao.discord_id)}, já passou do seu horário de saída "
            f"({hhmm(sessao.corte)}). Ainda está no chamado?")


def format_resolvido(chamado: Chamado, total_seg: int, pendentes: int) -> str:
    txt = (f"{mention(chamado.solicitante_id)}, o chamado **{chamado.jira_key}** foi marcado "
           f"como resolvido por {mention(chamado.responsavel_id)}. "
           f"Total registrado: **{timer.formatar_duracao(total_seg)}**.")
    if pendentes:
        txt += (f"\n⚠️ {pendentes} sessão(ões) ainda aguardando confirmação — "
                f"use os botões nas mensagens de pausa.")
    return txt


# --------------------------------------------------------------------------
# Núcleo (store/jira injetados)
# --------------------------------------------------------------------------
def _chamado_ou_erro(store, chamado_id: int) -> Chamado:
    c = store.get_chamado(chamado_id)
    if c is None:
        raise ChamadoErro("Chamado não encontrado.")
    return c


def _exigir_responsavel(chamado: Chamado, user_id: int) -> None:
    if user_id != chamado.responsavel_id:
        raise ChamadoErro(
            f"Só o responsável pelo chamado ({mention(chamado.responsavel_id)}) pode usar estes botões.")


def verificar_vinculos(store, solicitante_id: int, responsavel_id: int):
    """Retorna (solicitante, responsável, erro). `erro` lista quem falta vincular."""
    sol, resp = store.get_usuario(solicitante_id), store.get_usuario(responsavel_id)
    faltando = []
    if not (sol and sol.jira_account_id):
        faltando.append(mention(solicitante_id))
    if not (resp and resp.jira_account_id):
        faltando.append(mention(responsavel_id))
    if faltando:
        return sol, resp, ("Falta vincular o Jira de " + " e ".join(faltando) +
                           ". Peça a um administrador para cadastrar (`/chamados-admin cadastrar`).")
    return sol, resp, None


async def acao_iniciar(store, jira_getter: Callable[[], Any], chamado_id: int, user_id: int,
                       now: datetime):
    """Inicia/retoma o cronômetro. Retorna (chamado, sessao, aviso_jira|None)."""
    chamado = _chamado_ou_erro(store, chamado_id)
    _exigir_responsavel(chamado, user_id)
    if chamado.status == "resolvido":
        raise ChamadoErro("Este chamado já foi resolvido.")
    primeira_vez = chamado.status == "aberto"
    try:
        sessao = store.iniciar_sessao(chamado_id, user_id, now)
    except SessaoJaAberta as e:
        if e.mesmo_chamado:
            raise ChamadoErro("O cronômetro já está rodando neste chamado.")
        link = f"<#{e.chamado.thread_id}>" if e.chamado.thread_id else e.chamado.jira_key
        raise ChamadoErro(f"Você já tem um cronômetro aberto no chamado {e.chamado.jira_key} "
                          f"({link}). Pause-o antes de iniciar outro.")
    except TransicaoInvalida as e:
        raise ChamadoErro(str(e))
    aviso = None
    if primeira_vez:
        try:
            await asyncio.to_thread(jira_getter().transicionar, chamado.jira_key, "indeterminate")
        except Exception as exc:
            logger.warning("Falha ao mover %s para em andamento no Jira: %s", chamado.jira_key, exc)
            reason = getattr(exc, "reason", None) or "erro inesperado"
            aviso = (f"O cronômetro iniciou, mas não consegui mover {chamado.jira_key} "
                     f"para \"em andamento\" no Jira ({reason}).")
    return store.get_chamado(chamado_id), sessao, aviso


def acao_pausar(store, chamado_id: int, user_id: int, now: datetime, *, checar_dono: bool = True):
    """Pausa a sessão aberta do chamado. Retorna a sessão (pendente)."""
    chamado = _chamado_ou_erro(store, chamado_id)
    if checar_dono:
        _exigir_responsavel(chamado, user_id)
    aberta = store.sessao_aberta_do_chamado(chamado_id)
    if aberta is None:
        raise ChamadoErro("Não há cronômetro rodando neste chamado.")
    try:
        return store.pausar_sessao(aberta.id, now)
    except TransicaoInvalida as e:
        raise ChamadoErro(str(e))


async def acao_confirmar(store, jira_getter: Callable[[], Any], sessao_id: int, user_id: int,
                         duracao_seg: Optional[int] = None) -> Sessao:
    """Confirma e envia o worklog ao Jira. Em falha do Jira a sessão segue pendente."""
    s = store.get_sessao(sessao_id)
    if s is None:
        raise ChamadoErro("Sessão não encontrada.")
    if s.discord_id != user_id:
        raise ChamadoErro(f"Só {mention(s.discord_id)} pode confirmar esta sessão.")
    if s.status != "pendente":
        raise ChamadoErro("Esta sessão já foi processada.")
    chamado = _chamado_ou_erro(store, s.chamado_id)
    dur = duracao_seg or duracao_proposta(s)
    # Clique duplo: sem esta trava, dois cliques rápidos gerariam dois worklogs no Jira.
    if s.id in _ENVIANDO:
        raise ChamadoErro("Esta sessão já está sendo registrada no Jira.")
    _ENVIANDO.add(s.id)
    try:
        try:
            store.confirmar_sessao(s.id, dur)
        except (ValueError, TransicaoInvalida) as e:
            raise ChamadoErro(str(e))
        try:
            wid = await asyncio.to_thread(jira_getter().registrar_worklog, chamado.jira_key, s.inicio, dur)
        except JiraError as e:
            raise ChamadoErro(f"Não consegui registrar no Jira: {e.reason} "
                              f"A sessão continua pendente — tente confirmar de novo.")
        try:
            return store.marcar_enviada(s.id, wid)
        except TransicaoInvalida as e:
            raise ChamadoErro(str(e))
    finally:
        _ENVIANDO.discard(s.id)


def acao_descartar(store, sessao_id: int, user_id: int) -> Sessao:
    s = store.get_sessao(sessao_id)
    if s is None:
        raise ChamadoErro("Sessão não encontrada.")
    if s.discord_id != user_id:
        raise ChamadoErro(f"Só {mention(s.discord_id)} pode descartar esta sessão.")
    if s.status != "pendente":
        raise ChamadoErro("Esta sessão já foi processada.")
    if s.id in _ENVIANDO:
        raise ChamadoErro("Esta sessão já está sendo registrada no Jira.")
    try:
        return store.descartar_sessao(s.id)
    except TransicaoInvalida as e:
        raise ChamadoErro(str(e))


@dataclass
class ResolverResultado:
    chamado: Chamado
    sessao_pausada: Optional[Sessao]
    pendentes: int
    total_seg: int
    erro_jira: Optional[str] = None  # se preenchido, o chamado NÃO foi marcado como resolvido


async def acao_resolver(store, jira_getter: Callable[[], Any], chamado_id: int, user_id: int,
                        now: datetime) -> ResolverResultado:
    chamado = _chamado_ou_erro(store, chamado_id)
    _exigir_responsavel(chamado, user_id)
    if chamado.status == "resolvido":
        raise ChamadoErro("Este chamado já foi resolvido.")
    pausada = None
    if store.sessao_aberta_do_chamado(chamado_id):
        pausada = acao_pausar(store, chamado_id, user_id, now)
    pendentes = len(store.sessoes_pendentes_do_chamado(chamado_id))
    total = store.total_segundos_enviados(chamado_id)
    try:
        await asyncio.to_thread(jira_getter().transicionar, chamado.jira_key, "done")
    except JiraError as e:
        return ResolverResultado(store.get_chamado(chamado_id), pausada, pendentes, total, e.reason)
    try:
        resolvido = store.atualizar_status(chamado_id, "resolvido", now)
    except TransicaoInvalida as e:
        raise ChamadoErro(str(e))
    return ResolverResultado(resolvido, pausada, pendentes, total)


async def acao_continuar(store, sessao_id: int, user_id: int, now: datetime) -> Sessao:
    s = _sessao_aberta_do_dono(store, sessao_id, user_id)
    return store.continuar_sessao(s.id, now)


def acao_pausar_no_corte(store, sessao_id: int, user_id: int) -> Sessao:
    s = _sessao_aberta_do_dono(store, sessao_id, user_id)
    return store.pausar_sessao(s.id, s.corte)


def _sessao_aberta_do_dono(store, sessao_id: int, user_id: int) -> Sessao:
    s = store.get_sessao(sessao_id)
    if s is None:
        raise ChamadoErro("Sessão não encontrada.")
    if s.discord_id != user_id:
        raise ChamadoErro(f"Só {mention(s.discord_id)} pode responder a este aviso.")
    if s.status != "aberta":
        raise ChamadoErro("Esta sessão já não está em andamento.")
    return s


async def criar_chamado_jira(jira, project_key: str, titulo: str, descricao: str,
                             responsavel, solicitante, tarefa: Optional[str],
                             labels: Optional[list] = None, prioridade: Optional[str] = None):
    """Cria a issue e (opcionalmente) vincula à tarefa. Falha no vínculo não desfaz nada.
    Retorna (ChamadoIssue, aviso_vinculo|None)."""
    issue = await asyncio.to_thread(
        jira.criar_chamado, project_key, titulo, descricao,
        responsavel.jira_account_id, solicitante.jira_account_id, solicitante.jira_nome,
        labels=labels, prioridade=prioridade)
    aviso = None
    if tarefa:
        try:
            await asyncio.to_thread(jira.vincular_issues, tarefa, issue.key)
        except Exception as exc:
            logger.warning("Falha ao vincular %s a %s: %s", issue.key, tarefa, exc)
            reason = getattr(exc, "reason", None) or "erro inesperado"
            aviso = f"⚠️ Não consegui vincular este chamado à tarefa {tarefa} no Jira ({reason})."
    return issue, aviso


def label_jira(tipo_slug: str) -> str:
    return f"chamado-{tipo_slug}"


def cortar_palavra(texto: str, limite: int) -> str:
    """Normaliza espaços e corta em fronteira de palavra (com '…' se cortou)."""
    t = " ".join((texto or "").split())
    if len(t) <= limite:
        return t
    corte = t[:limite]
    if t[limite] != " " and " " in corte:
        corte = corte.rsplit(" ", 1)[0]
    return corte.rstrip(" ,.;:-") + "…"


def titulo_jira(tipo_label: str, tarefa: Optional[str], resumo: Optional[str],
                descricao: str) -> str:
    if tarefa:
        partes = [tipo_label, tarefa] + ([" ".join(resumo.split())] if resumo else [])
        return " · ".join(partes)[:TITULO_MAX]
    return f"{tipo_label} · {cortar_palavra(descricao, 60)}"[:TITULO_MAX]


def nome_topico(key: str, tipo_label: str, tarefa: Optional[str], descricao: str) -> str:
    fim = tarefa if tarefa else cortar_palavra(descricao, 50)
    return f"{key} · {tipo_label} · {fim}"[:100]


def texto_travado(tarefa: Optional[str], resumo: Optional[str], responsavel: str,
                  solicitante: str) -> str:
    quem = f"Responsável: {responsavel} · Solicitante: {solicitante}"
    if tarefa:
        cab = f"🔒 **Tarefa:** {tarefa}" + (f" · {' '.join(resumo.split())}" if resumo else "")
    else:
        cab = "🔒 **Sem tarefa relacionada** (nova demanda)"
    return f"{cab}\n{quem}"


def validar_pre_modal(store, solicitante_id: int, responsavel_id: int, responsavel_bot: bool,
                      tarefa_txt: Optional[str], projeto_configurado: bool) -> Optional[str]:
    """Validações rápidas, sem rede. Retorna a key normalizada (ou None)."""
    if responsavel_bot:
        raise ChamadoErro("Não é possível abrir chamado para um bot.")
    if responsavel_id == solicitante_id:
        raise ChamadoErro("Não é possível abrir chamado para si mesmo.")
    if not projeto_configurado:
        raise ChamadoErro("Chamados não configurados: defina JIRA_CHAMADOS_PROJECT.")
    _, _, erro = verificar_vinculos(store, solicitante_id, responsavel_id)
    if erro:
        raise ChamadoErro(erro)
    try:
        return normalizar_tarefa(tarefa_txt or "")
    except ValueError as e:
        raise ChamadoErro(str(e))


def verificar_regras_abertura(store, solicitante_id: int, responsavel_id: int, tipo: str,
                              urgencia: str, descricao: str) -> None:
    if tipo not in TIPO_LABEL:
        raise ChamadoErro("Escolha o tipo de ajuda.")
    if urgencia not in URGENCIA_LABEL:
        raise ChamadoErro("Urgência inválida.")
    if not (descricao or "").strip():
        raise ChamadoErro("A descrição é obrigatória.")
    _, _, erro = verificar_vinculos(store, solicitante_id, responsavel_id)
    if erro:
        raise ChamadoErro(erro)


async def opcoes_tarefa(store, jira_getter: Callable[[], Any], user_id: int,
                        current: str) -> list[tuple[str, str]]:
    """Opções (nome, key) do autocomplete de tarefa. Qualquer falha/timeout -> []."""
    try:
        u = store.get_usuario(user_id)
        if not (u and u.jira_account_id):
            return []
        termo = (current or "").strip()
        tarefas = await asyncio.wait_for(
            asyncio.to_thread(jira_getter().tarefas_abertas_do_usuario, u.jira_account_id, termo),
            timeout=AUTOCOMPLETE_TIMEOUT)
    except Exception:
        return []
    opcoes = [(f"{t.key} · {t.summary}"[:100], t.key) for t in tarefas][:25]
    chave = termo.upper()
    if ISSUE_KEY_RE.match(chave) and chave not in {v for _, v in opcoes}:
        opcoes.insert(0, (chave, chave))
        opcoes = opcoes[:25]
    return opcoes


@dataclass
class AberturaResultado:
    issue: Any
    chamado: Chamado
    titulo: str
    descricao: str
    tipo_label: str
    urgencia_label: str
    avisos: list


async def acao_abrir_chamado(store, jira, *, project: str, solicitante_id: int,
                             responsavel_id: int, tipo: str, urgencia: str, descricao: str,
                             tarefa: Optional[str],
                             arquivos: list[tuple[str, bytes, str]]) -> AberturaResultado:
    """Cria a issue (+ vínculo + anexos) e o registro no store; só o tópico fica de fora.

    Tarefa inexistente aborta SEM criar nada. Falhas de vínculo/anexo viram avisos.
    """
    verificar_regras_abertura(store, solicitante_id, responsavel_id, tipo, urgencia, descricao)
    sol, resp, _ = verificar_vinculos(store, solicitante_id, responsavel_id)
    descricao = descricao.strip()
    resumo = None
    if tarefa:
        t = await asyncio.to_thread(jira.obter_tarefa, tarefa)
        if t is None:
            raise ChamadoErro(f"Tarefa {tarefa} não encontrada no Jira.")
        resumo = t.summary
    tipo_label, urg_label = TIPO_LABEL[tipo], URGENCIA_LABEL[urgencia]
    titulo = titulo_jira(tipo_label, tarefa, resumo, descricao)
    issue, aviso_vinculo = await criar_chamado_jira(
        jira, project, titulo, descricao, resp, sol, tarefa,
        labels=[label_jira(tipo)], prioridade=urgencia)
    chamado = store.criar_chamado(
        issue.key, solicitante_id, titulo, jira_url=issue.url, responsavel_id=responsavel_id,
        tarefa_relacionada=tarefa, tipo=tipo_label, urgencia=urg_label)
    avisos = [aviso_vinculo] if aviso_vinculo else []
    enviar = []
    for nome, dados, ct in arquivos:
        if len(dados) > ANEXO_JIRA_MAX_BYTES:
            avisos.append(f"⚠️ {nome} tem mais de 10 MB e não foi enviado ao Jira "
                          f"(segue neste tópico).")
        else:
            enviar.append((nome, dados, ct))
    if enviar:
        try:
            await asyncio.to_thread(jira.anexar, issue.key, enviar)
        except Exception as exc:
            logger.warning("Falha ao anexar arquivos a %s: %s", issue.key, exc)
            reason = getattr(exc, "reason", None) or "erro inesperado"
            avisos.append(f"⚠️ Não consegui anexar os arquivos ao {issue.key} no Jira ({reason}).")
    return AberturaResultado(issue, chamado, titulo, descricao, tipo_label, urg_label, avisos)


async def processar_cortes(
    store, now: datetime,
    enviar_aviso: Callable[[Sessao], Awaitable[None]],
    enviar_auto_pausa: Callable[[Sessao], Awaitable[None]],
) -> tuple[int, int]:
    """Um ciclo do loop de corte. Retorna (avisadas, auto_pausadas).

    Auto-pausa tem precedência sobre aviso (ex.: bot ficou fora do ar). Falha em uma
    sessão é logada e não interrompe as demais.
    """
    abertas = store.sessoes_abertas()
    autos = timer.sessoes_para_auto_pausar(abertas, now)
    ids_auto = {s.id for s, _ in autos}
    avisar = [s for s in timer.sessoes_para_avisar(abertas, now) if s.id not in ids_auto]
    avisadas = pausadas = 0
    for s, fim in autos:
        try:
            pausada = store.pausar_sessao(s.id, fim, auto=True)
            pausadas += 1
            await enviar_auto_pausa(pausada)
        except Exception:
            logger.exception("Falha na auto-pausa da sessão %s", s.id)
    for s in avisar:
        try:
            await enviar_aviso(s)
            store.marcar_avisada(s.id, now)
            avisadas += 1
        except Exception:
            logger.exception("Falha ao avisar corte da sessão %s", s.id)
    return avisadas, pausadas


def is_chamado_thread(thread_id: int) -> bool:
    """True se o tópico pertence a um chamado (a LLM deve ignorá-lo)."""
    try:
        return _store().get_chamado_por_thread(thread_id) is not None
    except Exception:
        logger.exception("Falha ao consultar tópico de chamado")
        return False


# --------------------------------------------------------------------------
# Helpers Discord
# --------------------------------------------------------------------------
async def _responder(interaction: discord.Interaction, texto: str) -> None:
    """Resposta ephemeral (usa followup se a interação já foi reconhecida)."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(texto, ephemeral=True)
        else:
            await interaction.response.send_message(texto, ephemeral=True)
    except discord.HTTPException:
        logger.exception("Falha ao responder interação de chamado")


async def _seguro(interaction: discord.Interaction, coro: Awaitable[None]) -> None:
    try:
        await coro
    except ChamadoErro as e:
        await _responder(interaction, e.msg)
    except JiraError as e:
        await _responder(interaction, e.reason)
    except Exception:
        logger.exception("Erro inesperado em ação de chamado")
        await _responder(interaction, GENERIC_ERROR)


async def obter_thread(client: discord.Client, thread_id: int):
    """Busca o tópico (desarquivando se preciso). Propaga NotFound/Forbidden."""
    ch = client.get_channel(thread_id)
    if ch is None:
        ch = await client.fetch_channel(thread_id)
    if getattr(ch, "archived", False):
        await ch.edit(archived=False)
    return ch


def build_panel_view(chamado: Chamado) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    estilos = {"iniciar": discord.ButtonStyle.success, "pausar": discord.ButtonStyle.secondary,
               "retomar": discord.ButtonStyle.primary, "resolver": discord.ButtonStyle.danger}
    rotulos = {"iniciar": "▶ Iniciar", "pausar": "⏸ Pausar", "retomar": "▶ Retomar",
               "resolver": "✅ Resolver"}
    ativos = estado_botoes(chamado.status)
    for acao in CHAMADO_ACOES:
        view.add_item(ChamadoButton(acao, chamado.id, label=rotulos[acao], style=estilos[acao],
                                    disabled=not ativos[acao]))
    return view


def build_sessao_view(sessao_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(SessaoButton("confirmar", sessao_id, label="Confirmar", style=discord.ButtonStyle.success))
    view.add_item(SessaoButton("ajustar", sessao_id, label="Ajustar", style=discord.ButtonStyle.secondary))
    view.add_item(SessaoButton("descartar", sessao_id, label="Descartar", style=discord.ButtonStyle.danger))
    return view


def build_aviso_view(sessao: Sessao) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(AvisoButton("continuar", sessao.id, label="Continuar", style=discord.ButtonStyle.success))
    view.add_item(AvisoButton("pausar", sessao.id, label=f"Pausar às {hhmm(sessao.corte)}",
                              style=discord.ButtonStyle.secondary))
    return view


def status_text_for(store, chamado: Chamado) -> str:
    return format_status(chamado, store.sessao_aberta_do_chamado(chamado.id),
                         store.total_segundos_enviados(chamado.id))


async def refresh_panel(client: discord.Client, chamado_id: int) -> None:
    """Atualiza embed (status/total) e botões do painel. Nunca levanta."""
    try:
        store = _store()
        c = store.get_chamado(chamado_id)
        if not c or not c.thread_id or not c.mensagem_id:
            return
        thread = await obter_thread(client, c.thread_id)
        msg = await thread.fetch_message(c.mensagem_id)
        if not msg.embeds:
            return
        embed = set_status_field(msg.embeds[0], status_text_for(store, c))
        await msg.edit(embed=embed, view=build_panel_view(c))
    except Exception:
        logger.exception("Falha ao atualizar o painel do chamado %s", chamado_id)


async def postar_confirmacao(channel, sessao: Sessao) -> None:
    await channel.send(content=format_pausa(sessao), view=build_sessao_view(sessao.id),
                       allowed_mentions=ALLOWED_USERS)


# --------------------------------------------------------------------------
# Componentes persistentes
# --------------------------------------------------------------------------
class ChamadoButton(discord.ui.DynamicItem[discord.ui.Button], template=CHAMADO_TEMPLATE):
    def __init__(self, acao: str, chamado_id: int, *, label: Optional[str] = None,
                 style=discord.ButtonStyle.secondary, disabled: bool = False):
        super().__init__(discord.ui.Button(label=label or acao.capitalize(), style=style,
                                           disabled=disabled,
                                           custom_id=build_chamado_id(acao, chamado_id)))
        self.acao, self.chamado_id = acao, chamado_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["acao"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        await _seguro(interaction, handle_chamado(interaction, self.acao, self.chamado_id))


class SessaoButton(discord.ui.DynamicItem[discord.ui.Button], template=SESSAO_TEMPLATE):
    def __init__(self, acao: str, sessao_id: int, *, label: Optional[str] = None,
                 style=discord.ButtonStyle.secondary):
        super().__init__(discord.ui.Button(label=label or acao.capitalize(), style=style,
                                           custom_id=build_sessao_id(acao, sessao_id)))
        self.acao, self.sessao_id = acao, sessao_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["acao"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        await _seguro(interaction, handle_sessao(interaction, self.acao, self.sessao_id))


class AvisoButton(discord.ui.DynamicItem[discord.ui.Button], template=AVISO_TEMPLATE):
    def __init__(self, acao: str, sessao_id: int, *, label: Optional[str] = None,
                 style=discord.ButtonStyle.secondary):
        super().__init__(discord.ui.Button(label=label or acao.capitalize(), style=style,
                                           custom_id=build_aviso_id(acao, sessao_id)))
        self.acao, self.sessao_id = acao, sessao_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["acao"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        await _seguro(interaction, handle_aviso(interaction, self.acao, self.sessao_id))


DYNAMIC_ITEMS = (ChamadoButton, SessaoButton, AvisoButton)


def register_chamados_components(client: discord.Client) -> None:
    """Registra os DynamicItems persistentes (chamar no setup_hook)."""
    client.add_dynamic_items(*DYNAMIC_ITEMS)


# --------------------------------------------------------------------------
# Handlers dos botões
# --------------------------------------------------------------------------
async def handle_chamado(interaction: discord.Interaction, acao: str, chamado_id: int) -> None:
    store = _store()
    chamado = _chamado_ou_erro(store, chamado_id)
    _exigir_responsavel(chamado, interaction.user.id)  # antes do defer: erro ephemeral direto
    await interaction.response.defer()
    now, uid = _agora(), interaction.user.id
    channel = interaction.channel

    if acao in ("iniciar", "retomar"):
        _, sessao, aviso = await acao_iniciar(store, _jira, chamado_id, uid, now)
        await channel.send(
            f"▶ {mention(uid)} {'retomou' if acao == 'retomar' else 'iniciou'} o atendimento "
            f"({ts(sessao.inicio, 't')}). Corte previsto às {hhmm(sessao.corte)}.",
            allowed_mentions=ALLOWED_USERS)
        if aviso:
            await _responder(interaction, aviso)
    elif acao == "pausar":
        sessao = acao_pausar(store, chamado_id, uid, now)
        await postar_confirmacao(channel, sessao)
    elif acao == "resolver":
        res = await acao_resolver(store, _jira, chamado_id, uid, now)
        if res.sessao_pausada:
            await postar_confirmacao(channel, res.sessao_pausada)
        if res.erro_jira:
            await _responder(interaction, f"Não consegui marcar como resolvido no Jira: "
                                          f"{res.erro_jira} O chamado continua aberto.")
        else:
            await channel.send(format_resolvido(res.chamado, res.total_seg, res.pendentes),
                               allowed_mentions=ALLOWED_USERS)
    await refresh_panel(interaction.client, chamado_id)


async def _confirmar_e_editar(interaction: discord.Interaction, message: Optional[discord.Message],
                              sessao_id: int, duracao_seg: Optional[int]) -> None:
    store = _store()
    try:
        s = await acao_confirmar(store, _jira, sessao_id, interaction.user.id, duracao_seg)
    except ChamadoErro:
        atual = store.get_sessao(sessao_id)
        if message is not None and atual is not None and atual.status == "pendente":
            try:  # mostra a duração ajustada mesmo com o Jira fora
                await message.edit(content=format_pausa(atual))
            except discord.HTTPException:
                pass
        raise
    if message is not None:
        await message.edit(content=format_enviada(s), view=None, allowed_mentions=ALLOWED_USERS)
    await refresh_panel(interaction.client, s.chamado_id)


async def handle_sessao(interaction: discord.Interaction, acao: str, sessao_id: int) -> None:
    store = _store()
    s = store.get_sessao(sessao_id)
    if s is None:
        raise ChamadoErro("Sessão não encontrada.")
    if s.discord_id != interaction.user.id:
        raise ChamadoErro(f"Só {mention(s.discord_id)} pode usar estes botões.")
    if s.status != "pendente":
        raise ChamadoErro("Esta sessão já foi processada.")
    if acao == "ajustar":
        await interaction.response.send_modal(AjusteModal(s, interaction.message))
        return
    await interaction.response.defer()
    if acao == "confirmar":
        await _confirmar_e_editar(interaction, interaction.message, sessao_id, None)
    elif acao == "descartar":
        d = acao_descartar(store, sessao_id, interaction.user.id)
        await interaction.message.edit(content=format_descartada(d), view=None,
                                       allowed_mentions=ALLOWED_USERS)
        await refresh_panel(interaction.client, d.chamado_id)


async def handle_aviso(interaction: discord.Interaction, acao: str, sessao_id: int) -> None:
    store = _store()
    try:
        s = _sessao_aberta_do_dono(store, sessao_id, interaction.user.id)
    except ChamadoErro as e:
        atual = store.get_sessao(sessao_id)
        if atual is not None and atual.status != "aberta" and atual.discord_id == interaction.user.id:
            try:  # aviso obsoleto: remove os botões
                await interaction.message.edit(view=None)
            except discord.HTTPException:
                pass
        raise e
    await interaction.response.defer()
    now = _agora()
    if acao == "continuar":
        nova = await acao_continuar(store, sessao_id, interaction.user.id, now)
        await interaction.message.edit(
            content=f"{mention(s.discord_id)} segue no chamado — próximo aviso às {hhmm(nova.corte)}.",
            view=None, allowed_mentions=ALLOWED_USERS)
    elif acao == "pausar":
        pausada = acao_pausar_no_corte(store, sessao_id, interaction.user.id)
        await interaction.message.edit(
            content=f"{mention(s.discord_id)} pausou às {hhmm(s.corte)}.", view=None,
            allowed_mentions=ALLOWED_USERS)
        await postar_confirmacao(interaction.channel, pausada)
        await refresh_panel(interaction.client, pausada.chamado_id)


class AjusteModal(discord.ui.Modal, title="Ajustar duração"):
    def __init__(self, sessao: Sessao, message: Optional[discord.Message]):
        super().__init__()
        self.sessao_id = sessao.id
        self.message = message
        # instância própria (itens declarados na classe seriam compartilhados entre modais)
        self.duracao = discord.ui.TextInput(
            label="Duração a registrar", placeholder="Ex.: 2h05, 45min, 1:30", max_length=20,
            default=timer.formatar_duracao(duracao_proposta(sessao)))
        self.add_item(self.duracao)

    async def on_submit(self, interaction: discord.Interaction):
        async def run():
            try:
                seg = timer.parse_duracao(str(self.duracao.value))
            except ValueError as e:
                raise ChamadoErro(str(e))
            await interaction.response.defer()
            await _confirmar_e_editar(interaction, self.message, self.sessao_id, seg)
        await _seguro(interaction, run())


# --------------------------------------------------------------------------
# /chamados-admin (somente administradores)
# --------------------------------------------------------------------------
def e_admin(user: Any) -> bool:
    """True se o usuário (Member) tem permissão de administrador no servidor."""
    perms = getattr(user, "guild_permissions", None)
    return bool(getattr(perms, "administrator", False))


def exigir_admin(user: Any) -> None:
    if not e_admin(user):
        raise ChamadoErro("Apenas administradores podem usar este comando.")


def format_usuarios(usuarios: list) -> str:
    if not usuarios:
        return "Nenhum membro cadastrado ainda. Use `/chamados-admin cadastrar`."
    linhas = [f"{mention(u.discord_id)} ↔ **{discord.utils.escape_markdown(u.jira_nome or 'sem nome')}**"
              f" · saída {u.horario_saida}" for u in usuarios]
    texto = f"**Membros cadastrados ({len(usuarios)})**\n" + "\n".join(linhas)
    return texto if len(texto) <= 1900 else texto[:1900].rsplit("\n", 1)[0] + "\n…"


class CadastrarView(discord.ui.View):
    """Confirmação (ephemeral) do usuário do Jira encontrado para o membro."""

    def __init__(self, admin_id: int, membro_id: int, account_id: str, nome: str, horario: str):
        super().__init__(timeout=300)
        self.admin_id, self.membro_id = admin_id, membro_id
        self.account_id, self.nome, self.horario = account_id, nome, horario

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.admin_id and e_admin(interaction.user)

    @discord.ui.button(label="Confirmar", style=discord.ButtonStyle.success)
    async def confirmar(self, interaction: discord.Interaction, button: discord.ui.Button):
        _store().upsert_usuario(self.membro_id, self.account_id, self.nome, self.horario)
        await interaction.response.edit_message(
            content=(f"✅ {mention(self.membro_id)} cadastrado ↔ Jira "
                     f"**{discord.utils.escape_markdown(self.nome or 'sem nome')}**. "
                     f"Horário de saída: {self.horario}."), view=None,
            allowed_mentions=discord.AllowedMentions.none())
        self.stop()

    @discord.ui.button(label="Cancelar", style=discord.ButtonStyle.secondary)
    async def cancelar(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="Cadastro cancelado.", view=None)
        self.stop()


@app_commands.describe(membro="Membro do Discord", email="E-mail do membro no Jira",
                       horario_saida="Horário de saída do membro (padrão 17:00)")
async def admin_cadastrar_command(interaction: discord.Interaction, membro: discord.Member,
                                  email: str,
                                  horario_saida: str = timer.HORARIO_SAIDA_PADRAO) -> None:
    async def run():
        exigir_admin(interaction.user)
        try:
            horario = timer.normalizar_horario(horario_saida)
        except ValueError:
            raise ChamadoErro("Horário de saída inválido. Use o formato HH:MM (ex.: 17:00).")
        em = (email or "").strip()
        if "@" not in em:
            raise ChamadoErro("Informe um e-mail válido.")
        await interaction.response.defer(ephemeral=True)
        achado = await asyncio.to_thread(_jira().buscar_usuario_por_email, em)
        if not achado:
            raise ChamadoErro("Não encontrei esse e-mail no Jira. "
                              "(O Jira pode ocultar e-mails; tente outro.)")
        account_id, nome = achado
        view = CadastrarView(interaction.user.id, membro.id, account_id, nome, horario)
        await interaction.followup.send(
            f"Membro {membro.mention} ↔ Jira: "
            f"**{discord.utils.escape_markdown(nome or 'usuário sem nome')}**. "
            f"Confirme se é a pessoa certa (saída às {horario}).",
            view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    await _seguro(interaction, run())


async def admin_listar_command(interaction: discord.Interaction) -> None:
    async def run():
        exigir_admin(interaction.user)
        await interaction.response.send_message(
            format_usuarios(_store().listar_usuarios()), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
    await _seguro(interaction, run())


@app_commands.describe(membro="Membro a descadastrar")
async def admin_remover_command(interaction: discord.Interaction, membro: discord.Member) -> None:
    async def run():
        exigir_admin(interaction.user)
        ok = _store().remover_usuario(membro.id)
        await interaction.response.send_message(
            f"{membro.mention} removido." if ok else f"{membro.mention} não estava cadastrado.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    await _seguro(interaction, run())


# --------------------------------------------------------------------------
# /chamado
# --------------------------------------------------------------------------
class ChamadoModal(discord.ui.Modal):
    def __init__(self, responsavel: discord.Member, tarefa: Optional[str], texto: str):
        super().__init__(title=f"Chamado para {responsavel.display_name}"[:45])
        self.responsavel, self.tarefa = responsavel, tarefa
        self.travado = discord.ui.TextDisplay(texto[:4000])
        self.tipo = discord.ui.Select(
            placeholder="Escolha o tipo", min_values=1, max_values=1, required=True,
            options=[discord.SelectOption(label=lbl, value=slug) for slug, lbl in TIPOS])
        self.urgencia = discord.ui.Select(
            min_values=1, max_values=1, required=True,
            options=[discord.SelectOption(label=lbl, value=slug, default=(slug == URGENCIA_PADRAO))
                     for slug, lbl in URGENCIAS])
        self.descricao = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, required=True, max_length=DESCRICAO_MAX,
            placeholder="O que você precisa e o que já tentou")
        self.anexos = discord.ui.FileUpload(required=False, min_values=0, max_values=MAX_ANEXOS)
        self.add_item(self.travado)
        self.add_item(discord.ui.Label(text="Tipo de ajuda", component=self.tipo))
        self.add_item(discord.ui.Label(text="Urgência", component=self.urgencia))
        self.add_item(discord.ui.Label(text="Descrição", component=self.descricao))
        self.add_item(discord.ui.Label(text="Anexos", description="Opcional, até 5 arquivos",
                                       component=self.anexos))

    async def on_submit(self, interaction: discord.Interaction):
        tipo = self.tipo.values[0] if self.tipo.values else ""
        urg = self.urgencia.values[0] if self.urgencia.values else URGENCIA_PADRAO
        await _seguro(interaction, abrir_chamado(
            interaction, self.responsavel, self.tarefa, tipo, urg, str(self.descricao.value),
            list(self.anexos.values or [])))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        logger.error("Erro no modal de chamado", exc_info=error)
        await _responder(interaction, GENERIC_ERROR)


async def _canal_chamados(interaction: discord.Interaction):
    raw = os.environ.get("CHAMADOS_CHANNEL_ID", "").strip()
    if raw.isdigit():
        try:
            ch = interaction.client.get_channel(int(raw)) or await interaction.client.fetch_channel(int(raw))
            if ch is not None:
                return ch
        except discord.HTTPException:
            logger.warning("CHAMADOS_CHANNEL_ID=%s inacessível; usando o canal do comando", raw)
    ch = interaction.channel
    if isinstance(ch, discord.Thread):
        ch = ch.parent
    return ch


async def abrir_chamado(interaction: discord.Interaction, responsavel: discord.Member,
                        tarefa: Optional[str], tipo: str, urgencia: str, descricao: str,
                        anexos: list) -> None:
    project = settings.jira_chamados_project
    if not project:
        raise ChamadoErro("Chamados não configurados: defina JIRA_CHAMADOS_PROJECT.")
    store, jira = _store(), _jira()
    verificar_regras_abertura(store, interaction.user.id, responsavel.id, tipo, urgencia, descricao)
    await interaction.response.defer(ephemeral=True)

    arquivos: list[tuple[str, bytes, str]] = []
    avisos_leitura: list[str] = []
    for att in anexos:
        try:
            arquivos.append((att.filename, await att.read(),
                             att.content_type or "application/octet-stream"))
        except Exception:
            logger.exception("Falha ao ler anexo %s", getattr(att, "filename", "?"))
            avisos_leitura.append(f"⚠️ Não consegui ler o anexo {att.filename}.")

    res = await acao_abrir_chamado(
        store, jira, project=project, solicitante_id=interaction.user.id,
        responsavel_id=responsavel.id, tipo=tipo, urgencia=urgencia, descricao=descricao,
        tarefa=tarefa, arquivos=arquivos)
    res.avisos[:0] = avisos_leitura
    issue, chamado = res.issue, res.chamado
    try:
        canal = await _canal_chamados(interaction)
        thread = await canal.create_thread(
            name=nome_topico(issue.key, res.tipo_label, tarefa, res.descricao),
            type=discord.ChannelType.public_thread, auto_archive_duration=10080)
        tarefa_url = f"{jira.base_url}/browse/{tarefa}" if tarefa else None
        embed = build_panel_embed(
            key=issue.key, titulo=res.titulo, url=issue.url, solicitante_id=interaction.user.id,
            responsavel_id=responsavel.id, descricao=res.descricao, tarefa=tarefa,
            tarefa_url=tarefa_url, status_text=status_text_for(store, chamado),
            tipo=res.tipo_label, urgencia=res.urgencia_label)
        files = [discord.File(io.BytesIO(dados), filename=nome) for nome, dados, _ in arquivos]
        msg = await thread.send(
            content=f"{mention(interaction.user.id)} {mention(responsavel.id)}",
            embed=embed, view=build_panel_view(chamado), files=files or discord.utils.MISSING,
            allowed_mentions=ALLOWED_USERS)
        store.vincular_thread(chamado.id, thread.id, msg.id)
        if res.avisos:
            await thread.send("\n".join(res.avisos)[:2000])
    except Exception:
        logger.exception("Chamado %s criado no Jira, mas falhou ao criar o tópico", issue.key)
        await interaction.followup.send(
            f"O chamado **{issue.key}** foi criado no Jira ({issue.url}), mas não consegui criar o "
            f"tópico no Discord. Verifique as permissões do bot (criar tópicos públicos).",
            ephemeral=True)
        return
    await interaction.followup.send(f"Chamado **{issue.key}** aberto: {thread.mention}", ephemeral=True)


async def tarefa_autocomplete(interaction: discord.Interaction,
                              current: str) -> list[app_commands.Choice[str]]:
    try:
        opcoes = await opcoes_tarefa(_store(), _jira, interaction.user.id, current)
    except Exception:
        return []
    return [app_commands.Choice(name=n, value=v) for n, v in opcoes]


@app_commands.guild_only()
@app_commands.describe(responsavel="Quem vai atender o chamado",
                       tarefa="Tarefa do Jira relacionada (opcional; vazio = nova demanda)")
@app_commands.autocomplete(tarefa=tarefa_autocomplete)
async def chamado_command(interaction: discord.Interaction, responsavel: discord.Member,
                          tarefa: Optional[str] = None) -> None:
    async def run():
        chave = validar_pre_modal(
            _store(), interaction.user.id, responsavel.id, bool(responsavel.bot), tarefa,
            bool(settings.jira_chamados_project))
        resumo = None
        if chave:
            try:
                resumo = _jira().tarefa_em_cache(chave)  # sem rede: o modal tem de abrir em 3s
            except Exception:
                resumo = None
        texto = texto_travado(chave, getattr(resumo, "summary", None),
                              responsavel.display_name, interaction.user.display_name)
        await interaction.response.send_modal(ChamadoModal(responsavel, chave, texto))
    await _seguro(interaction, run())


def register_chamados_commands(tree: app_commands.CommandTree) -> None:
    admin = app_commands.Group(
        name="chamados-admin", description="Administração dos chamados (somente administradores)",
        default_permissions=discord.Permissions(administrator=True), guild_only=True)
    admin.add_command(app_commands.Command(
        name="cadastrar", description="Vincula um membro do Discord ao Jira",
        callback=admin_cadastrar_command))
    admin.add_command(app_commands.Command(
        name="listar", description="Lista os membros cadastrados", callback=admin_listar_command))
    admin.add_command(app_commands.Command(
        name="remover", description="Remove o cadastro de um membro", callback=admin_remover_command))
    tree.add_command(admin)
    tree.add_command(app_commands.Command(
        name="chamado", description="Abre um chamado de ajuda para alguém",
        callback=chamado_command))

# --------------------------------------------------------------------------
# Loop de corte
# --------------------------------------------------------------------------
class CortesRunner:
    """Executa ``processar_cortes`` a cada 5 min (e uma vez no startup)."""

    def __init__(self, bot: discord.Client):
        self.bot = bot
        self.loop = tasks.loop(minutes=5)(self._tick)
        self.loop.before_loop(self._before)
        self.loop.error(self._on_error)

    async def _before(self):
        await self.bot.wait_until_ready()

    async def _on_error(self, exc: BaseException):
        logger.error("Erro no loop de cortes (segue rodando): %r", exc)

    def start(self) -> None:
        if not self.loop.is_running():
            self.loop.start()

    def stop(self) -> None:
        self.loop.cancel()

    async def _thread_da_sessao(self, sessao: Sessao):
        chamado = _store().get_chamado(sessao.chamado_id)
        if chamado is None or not chamado.thread_id:
            raise RuntimeError(f"Chamado {sessao.chamado_id} sem tópico")
        return chamado, await obter_thread(self.bot, chamado.thread_id)

    async def enviar_aviso(self, sessao: Sessao) -> None:
        _, thread = await self._thread_da_sessao(sessao)
        await thread.send(content=format_aviso(sessao), view=build_aviso_view(sessao),
                          allowed_mentions=ALLOWED_USERS)

    async def enviar_auto_pausa(self, sessao: Sessao) -> None:
        chamado, thread = await self._thread_da_sessao(sessao)
        await postar_confirmacao(thread, sessao)
        await refresh_panel(self.bot, chamado.id)

    async def _tick(self):
        try:
            await processar_cortes(_store(), _agora(), self.enviar_aviso, self.enviar_auto_pausa)
        except Exception:
            logger.exception("Falha no ciclo de cortes de chamados")


def register_chamados_loop(bot: discord.Client) -> CortesRunner:
    runner = CortesRunner(bot)
    runner.start()
    bot.chamados_cortes = runner  # type: ignore[attr-defined]  # evita GC
    return runner
