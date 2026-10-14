"""Chamados no Discord: /chamados-admin, /chamado, card do chamado e cronômetro.

Regras de produto:
- Um card por chamado, no canal de chamados (o tópico criado a partir dele serve só para
  conversa). Os botões editam o card; nada de mensagens públicas a cada clique.
- Pausar registra direto no Jira (worklog). O responsável ajusta depois, se quiser.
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

CHAMADO_ACOES = ("alternar", "resolver")
LEGADO_ACOES = ("iniciar", "pausar", "retomar")  # botões de cards antigos -> "alternar"
SESSAO_ACOES = ("confirmar", "ajustar", "descartar")  # legado
AVISO_ACOES = ("continuar", "pausar")  # legado
CHAMADO_TEMPLATE = (r"chamado:(?P<acao>alternar|resolver|iniciar|pausar|retomar):"
                    r"(?P<id>[0-9]{1,12})")
SESSAO_TEMPLATE = r"sessao:(?P<acao>confirmar|ajustar|descartar):(?P<id>[0-9]{1,12})"
AVISO_TEMPLATE = r"aviso:(?P<acao>continuar|pausar):(?P<id>[0-9]{1,12})"
MSG_VERSAO_ANTERIOR = "Este botão é de uma versão anterior; use o card do chamado."
MSG_PENDENTE = "Não consegui registrar no Jira agora; vou tentar de novo automaticamente."
COR_STATUS = {"aberto": 0x2563EB, "em_andamento": 0xEAB308, "pausado": 0x6B7280,
              "resolvido": 0x16A34A}
DESC_CARD_MAX = 300

# Sessões com worklog em envio ao Jira / chamados com alternar em andamento
# (o bot roda em um único processo).
_ENVIANDO: set[int] = set()
_ALTERNANDO: set[int] = set()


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
    """'chamado:alternar:12' -> ('chamado', 'alternar', 12); None se inválido.

    Os ids antigos ``chamado:(iniciar|pausar|retomar)`` são normalizados para 'alternar'.
    """
    if not isinstance(custom_id, str) or len(custom_id) > 100:
        return None
    for grupo, tpl in (("chamado", CHAMADO_TEMPLATE), ("sessao", SESSAO_TEMPLATE),
                       ("aviso", AVISO_TEMPLATE)):
        m = re.fullmatch(tpl, custom_id)
        if m:
            return grupo, normalizar_acao(grupo, m["acao"]), int(m["id"])
    return None


def normalizar_acao(grupo: str, acao: str) -> str:
    return "alternar" if grupo == "chamado" and acao in LEGADO_ACOES else acao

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


def rotulo_alternar(status: str) -> str:
    return "⏸ Pausar" if status == "em_andamento" else "▶ Iniciar"


def estado_botoes(status: str) -> dict[str, bool]:
    """Quais botões do card ficam habilitados em cada status do chamado."""
    ativo = status != "resolvido"
    return {"alternar": ativo, "resolver": ativo}


def format_estado(chamado: Chamado, sessao_aberta: Optional[Sessao], total_seg: int, *,
                  pendentes: int = 0, pausa_auto_fim: Optional[datetime] = None) -> str:
    """Última linha do card: o que está acontecendo agora."""
    total = timer.formatar_duracao(total_seg)
    reg = f"Registrado: {total}"
    if chamado.status == "resolvido":
        linha = f"✅ Resolvido por {mention(chamado.responsavel_id)} · Total: {total}"
    elif sessao_aberta:
        linha = (f"⏱ Em andamento desde {ts(sessao_aberta.inicio, 't')} "
                 f"({ts(sessao_aberta.inicio, 'R')}) · {reg}")
    elif chamado.status == "pausado":
        if pausa_auto_fim is not None:
            linha = f"⏸ Pausado automaticamente às {hhmm(pausa_auto_fim)} · {reg}"
        else:
            linha = f"⏸ Pausado · {reg}"
    elif chamado.status == "em_andamento":
        linha = f"⏱ Em andamento · {reg}"
    else:
        linha = "🆕 Aguardando início"
    if pendentes:
        linha += " · ⚠️ registro pendente no Jira"
    return linha


def build_card_embed(*, key: str, url: Optional[str], solicitante_id: int, responsavel_id: int,
                     descricao: str, tarefa: Optional[str], tarefa_url: Optional[str],
                     status_text: str, status: str = "aberto",
                     tipo: Optional[str] = None, urgencia: Optional[str] = None) -> discord.Embed:
    """Card compacto: título, linha de contexto, descrição citada e estado."""
    contexto = f"{mention(solicitante_id)} → {mention(responsavel_id)}"
    if urgencia:
        contexto += f" · Urgência {urgencia}"
    if tarefa:
        contexto += f" · Tarefa: [{tarefa}]({tarefa_url})" if tarefa_url else f" · Tarefa: {tarefa}"
    corpo = [contexto]
    resumo = cortar_palavra(descricao, DESC_CARD_MAX)
    if resumo:
        corpo.append(f"> {resumo}")
    corpo.append("")
    corpo.append(status_text)
    titulo = f"{key} · {tipo}" if tipo else key
    return discord.Embed(title=titulo[:256], url=url or None, description="\n".join(corpo)[:4000],
                         color=COR_STATUS.get(status, COR_STATUS["aberto"]))


def atualizar_embed_card(embed: discord.Embed, status_text: str, status: str) -> discord.Embed:
    """Troca o estado (última linha) e a cor do card. Cards no formato anterior (com campo
    'Status') têm o campo atualizado em vez da descrição."""
    if any(f.name == "Status" for f in embed.fields):
        set_status_field(embed, status_text)
    else:
        cabeca = (embed.description or "").rsplit("\n\n", 1)[0]
        embed.description = f"{cabeca}\n\n{status_text}"[:4000]
    embed.colour = discord.Colour(COR_STATUS.get(status, COR_STATUS["aberto"]))
    return embed


def set_status_field(embed: discord.Embed, status_text: str) -> discord.Embed:
    """Atualiza (ou cria) o campo 'Status' do embed (cards no formato anterior)."""
    for i, f in enumerate(embed.fields):
        if f.name == "Status":
            embed.set_field_at(i, name="Status", value=status_text[:1024], inline=False)
            return embed
    embed.add_field(name="Status", value=status_text[:1024], inline=False)
    return embed


def duracao_proposta(sessao: Sessao) -> int:
    """Duração a registrar: a já ajustada, ou a bruta (fim - início) limitada a [60s, 16h]."""
    if sessao.duracao_confirmada_seg:
        return sessao.duracao_confirmada_seg
    return min(max(sessao.duracao_seg or 0, 60), timer.DURACAO_MAXIMA_SEG)


def format_registradas(sessao: Sessao) -> str:
    return f"{timer.formatar_duracao(sessao.duracao_confirmada_seg or 0)} registradas no Jira"


def format_resolvido(chamado: Chamado, total_seg: int, pendentes: int, nome: str = "") -> str:
    """Única mensagem pública do chamado: avisa o solicitante no tópico."""
    quem = discord.utils.escape_mentions(nome) if nome else mention(chamado.responsavel_id)
    txt = (f"{mention(chamado.solicitante_id)} ✅ Resolvido por {quem} · "
           f"Total: {timer.formatar_duracao(total_seg)}")
    if pendentes:
        txt += " · ⚠️ registro pendente no Jira"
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


async def acao_registrar(store, jira_getter: Callable[[], Any], sessao_id: int,
                         duracao_seg: Optional[int] = None) -> Optional[Sessao]:
    """Envia o worklog de uma sessão pendente ao Jira (pendente -> enviada).

    Retorna a sessão enviada, ou None se o Jira falhou (a sessão segue pendente e o loop
    tenta de novo). Levanta ChamadoErro se a sessão não está pendente ou já está sendo
    registrada (clique duplo).
    """
    s = store.get_sessao(sessao_id)
    if s is None:
        raise ChamadoErro("Sessão não encontrada.")
    if s.status != "pendente":
        raise ChamadoErro("Esta sessão já foi processada.")
    if s.id in _ENVIANDO:
        raise ChamadoErro("Esta sessão já está sendo registrada no Jira.")
    chamado = _chamado_ou_erro(store, s.chamado_id)
    _ENVIANDO.add(s.id)
    try:
        dur = duracao_seg or duracao_proposta(s)
        try:
            wid = await asyncio.to_thread(jira_getter().registrar_worklog, chamado.jira_key,
                                          s.inicio, dur)
        except Exception as exc:
            logger.warning("Falha ao registrar sessão %s em %s no Jira: %s",
                           s.id, chamado.jira_key, exc)
            return None
        try:
            return store.registrar_envio(s.id, dur, wid)
        except (ValueError, TransicaoInvalida) as e:
            raise ChamadoErro(str(e))
    finally:
        _ENVIANDO.discard(s.id)


async def acao_ajustar(store, jira_getter: Callable[[], Any], sessao_id: int, user_id: int,
                       duracao_seg: int) -> Sessao:
    """Ajusta a duração de uma sessão já registrada (Jira primeiro, depois o store)."""
    s = store.get_sessao(sessao_id)
    if s is None:
        raise ChamadoErro("Sessão não encontrada.")
    if s.discord_id != user_id:
        raise ChamadoErro(f"Só {mention(s.discord_id)} pode ajustar esta sessão.")
    if s.status != "enviada" or not s.worklog_id:
        raise ChamadoErro("Esta sessão ainda não foi registrada no Jira.")
    try:
        timer.validar_duracao(duracao_seg)
    except ValueError as e:
        raise ChamadoErro(str(e))
    chamado = _chamado_ou_erro(store, s.chamado_id)
    if s.id in _ENVIANDO:
        raise ChamadoErro("Esta sessão já está sendo atualizada no Jira.")
    _ENVIANDO.add(s.id)
    try:
        try:
            await asyncio.to_thread(jira_getter().atualizar_worklog, chamado.jira_key,
                                    s.worklog_id, duracao_seg)
        except JiraError as e:
            raise ChamadoErro(f"Não consegui ajustar no Jira: {e.reason}")
        except Exception:
            logger.exception("Falha ao ajustar worklog da sessão %s", s.id)
            raise ChamadoErro("Não consegui ajustar no Jira agora. Tente de novo em instantes.")
        try:
            return store.ajustar_sessao_enviada(s.id, duracao_seg)
        except (ValueError, TransicaoInvalida) as e:
            raise ChamadoErro(str(e))
    finally:
        _ENVIANDO.discard(s.id)


@dataclass
class AlternarResultado:
    chamado: Chamado
    acao: str                       # "iniciou" | "pausou"
    sessao: Optional[Sessao]        # sessão iniciada, ou a pausada (enviada ou pendente)
    registrada: bool = False        # True se a pausa já foi registrada no Jira
    aviso: Optional[str] = None


async def acao_alternar(store, jira_getter: Callable[[], Any], chamado_id: int, user_id: int,
                        now: datetime) -> AlternarResultado:
    """Botão único: inicia se está parado; pausa e REGISTRA no Jira se está rodando."""
    chamado = _chamado_ou_erro(store, chamado_id)
    _exigir_responsavel(chamado, user_id)
    if chamado.status == "resolvido":
        raise ChamadoErro("Este chamado já foi resolvido.")
    if chamado_id in _ALTERNANDO:
        raise ChamadoErro("Aguarde um instante: a ação anterior ainda está sendo processada.")
    _ALTERNANDO.add(chamado_id)
    try:
        if store.sessao_aberta_do_chamado(chamado_id):
            pausada = acao_pausar(store, chamado_id, user_id, now)
            enviada = await acao_registrar(store, jira_getter, pausada.id)
            return AlternarResultado(store.get_chamado(chamado_id), "pausou",
                                     enviada or store.get_sessao(pausada.id), enviada is not None)
        _, sessao, aviso = await acao_iniciar(store, jira_getter, chamado_id, user_id, now)
        return AlternarResultado(store.get_chamado(chamado_id), "iniciou", sessao, False, aviso)
    finally:
        _ALTERNANDO.discard(chamado_id)


@dataclass
class ResolverResultado:
    chamado: Chamado
    sessao: Optional[Sessao]        # sessão pausada agora (enviada ou pendente), se havia
    registrada: bool                # True se `sessao` já foi registrada no Jira
    pendentes: int
    total_seg: int                  # calculado DEPOIS do registro
    erro_jira: Optional[str] = None  # se preenchido, o chamado NÃO foi marcado como resolvido


async def acao_resolver(store, jira_getter: Callable[[], Any], chamado_id: int, user_id: int,
                        now: datetime) -> ResolverResultado:
    chamado = _chamado_ou_erro(store, chamado_id)
    _exigir_responsavel(chamado, user_id)
    if chamado.status == "resolvido":
        raise ChamadoErro("Este chamado já foi resolvido.")
    if chamado_id in _ALTERNANDO:
        raise ChamadoErro("Aguarde um instante: a ação anterior ainda está sendo processada.")
    _ALTERNANDO.add(chamado_id)
    try:
        pausada = enviada = None
        if store.sessao_aberta_do_chamado(chamado_id):
            pausada = acao_pausar(store, chamado_id, user_id, now)
        for p in store.sessoes_pendentes_do_chamado(chamado_id):  # inclui retentativas antigas
            try:
                env = await acao_registrar(store, jira_getter, p.id)
            except ChamadoErro:
                continue
            if pausada is not None and p.id == pausada.id:
                enviada = env
        if pausada is not None:
            pausada = enviada or store.get_sessao(pausada.id)
        pendentes = len(store.sessoes_pendentes_do_chamado(chamado_id))
        total = store.total_segundos_enviados(chamado_id)
        try:
            await asyncio.to_thread(jira_getter().transicionar, chamado.jira_key, "done")
        except Exception as exc:
            logger.warning("Falha ao resolver %s no Jira: %s", chamado.jira_key, exc)
            reason = getattr(exc, "reason", None) or "Erro inesperado."
            return ResolverResultado(store.get_chamado(chamado_id), pausada, enviada is not None,
                                     pendentes, total, reason)
        try:
            resolvido = store.atualizar_status(chamado_id, "resolvido", now)
        except TransicaoInvalida as e:
            raise ChamadoErro(str(e))
        return ResolverResultado(resolvido, pausada, enviada is not None, pendentes, total)
    finally:
        _ALTERNANDO.discard(chamado_id)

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
    store, jira_getter: Callable[[], Any], now: datetime,
    atualizar_card: Callable[[int], Awaitable[None]],
) -> tuple[int, int]:
    """Um ciclo do loop. Retorna (auto_pausadas, reenviadas). Sem mensagens nem menções.

    (a) sessões abertas que passaram do corte são pausadas NO corte e registradas no Jira;
    (b) sessões pendentes (Jira falhou antes) são registradas de novo.
    Falha em uma sessão é logada e não interrompe as demais.
    """
    pausadas = reenviadas = 0
    tentadas: set[int] = set()
    for s, fim in timer.sessoes_vencidas(store.sessoes_abertas(), now):
        try:
            p = store.pausar_sessao(s.id, fim, auto=True)
            pausadas += 1
            tentadas.add(p.id)
            await acao_registrar(store, jira_getter, p.id)
            await atualizar_card(p.chamado_id)
        except Exception:
            logger.exception("Falha na auto-pausa da sessão %s", s.id)
    for p in store.sessoes_pendentes():
        if p.id in tentadas:
            continue
        try:
            if await acao_registrar(store, jira_getter, p.id) is not None:
                reenviadas += 1
                await atualizar_card(p.chamado_id)
        except Exception:
            logger.exception("Falha ao reenviar a sessão %s ao Jira", p.id)
    return pausadas, reenviadas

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


def build_card_view(chamado: Chamado) -> Optional[discord.ui.View]:
    """Botões do card; None (sem botões) quando o chamado está resolvido."""
    if chamado.status == "resolvido":
        return None
    view = discord.ui.View(timeout=None)
    view.add_item(ChamadoButton(
        "alternar", chamado.id, label=rotulo_alternar(chamado.status),
        style=(discord.ButtonStyle.secondary if chamado.status == "em_andamento"
               else discord.ButtonStyle.success)))
    view.add_item(ChamadoButton("resolver", chamado.id, label="✅ Resolver",
                                style=discord.ButtonStyle.primary))
    return view


def status_text_for(store, chamado: Chamado) -> str:
    pausa_auto = None
    if chamado.status == "pausado":
        ultimas = [s for s in store.sessoes_do_chamado(chamado.id)
                   if s.fim and s.status in ("pendente", "enviada")]
        if ultimas and ultimas[-1].auto_pausada:
            pausa_auto = ultimas[-1].fim
    return format_estado(
        chamado, store.sessao_aberta_do_chamado(chamado.id),
        store.total_segundos_enviados(chamado.id),
        pendentes=len(store.sessoes_pendentes_do_chamado(chamado.id)), pausa_auto_fim=pausa_auto)


def embed_atualizado(store, chamado: Chamado, embed: discord.Embed) -> discord.Embed:
    return atualizar_embed_card(embed, status_text_for(store, chamado), chamado.status)


def so_usuario(user_id: int) -> discord.AllowedMentions:
    """Permite mencionar apenas este usuário."""
    return discord.AllowedMentions(users=[discord.Object(id=user_id)], roles=False,
                                   everyone=False)


def _canal_pai_configurado(client: discord.Client):
    raw = os.environ.get("CHAMADOS_CHANNEL_ID", "").strip()
    return client.get_channel(int(raw)) if raw.isdigit() else None


async def localizar_card(client: discord.Client, chamado: Chamado) -> discord.Message:
    """Acha a mensagem do card. Chamados novos: no canal pai (thread.id == message.id);
    chamados antigos: dentro do tópico. Propaga erros do Discord."""
    if not chamado.thread_id or not chamado.mensagem_id:
        raise LookupError("Chamado sem card vinculado")
    if chamado.thread_id == chamado.mensagem_id:
        canal = None
        try:
            thread = client.get_channel(chamado.thread_id) or await client.fetch_channel(
                chamado.thread_id)
            canal = getattr(thread, "parent", None)
        except discord.HTTPException:
            pass  # tópico não existe (falha ao criá-lo): o card está no canal configurado
        canal = canal or _canal_pai_configurado(client)
        if canal is None:
            raise LookupError("Canal do card não encontrado")
    else:
        canal = await obter_thread(client, chamado.thread_id)
    return await canal.fetch_message(chamado.mensagem_id)


async def refresh_panel(client: discord.Client, chamado_id: int) -> None:
    """Atualiza estado, cor e botões do card. Nunca levanta."""
    try:
        store = _store()
        c = store.get_chamado(chamado_id)
        if not c:
            return
        msg = await localizar_card(client, c)
        if not msg.embeds:
            return
        await msg.edit(embed=embed_atualizado(store, c, msg.embeds[0]), view=build_card_view(c))
    except Exception:
        logger.exception("Falha ao atualizar o card do chamado %s", chamado_id)


async def _editar_card(interaction: discord.Interaction, chamado_id: int) -> None:
    """Edita o card em resposta ao clique (interação já reconhecida com defer)."""
    store = _store()
    c = store.get_chamado(chamado_id)
    msg = interaction.message
    if c is None:
        return
    if msg is None or not msg.embeds:
        await refresh_panel(interaction.client, chamado_id)
        return
    try:
        await interaction.edit_original_response(
            embed=embed_atualizado(store, c, msg.embeds[0]), view=build_card_view(c))
    except discord.HTTPException:
        logger.exception("Falha ao editar o card do chamado %s", chamado_id)


# --------------------------------------------------------------------------
# Componentes persistentes
# --------------------------------------------------------------------------
class ChamadoButton(discord.ui.DynamicItem[discord.ui.Button], template=CHAMADO_TEMPLATE):
    def __init__(self, acao: str, chamado_id: int, *, label: Optional[str] = None,
                 style=discord.ButtonStyle.secondary, disabled: bool = False):
        acao = normalizar_acao("chamado", acao)
        super().__init__(discord.ui.Button(label=label or acao.capitalize(), style=style,
                                           disabled=disabled,
                                           custom_id=build_chamado_id(acao, chamado_id)))
        self.acao, self.chamado_id = acao, chamado_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["acao"], int(match["id"]))  # ids antigos viram 'alternar'

    async def callback(self, interaction: discord.Interaction):
        await _seguro(interaction, handle_chamado(interaction, self.acao, self.chamado_id))


class SessaoButton(discord.ui.DynamicItem[discord.ui.Button], template=SESSAO_TEMPLATE):
    """Botão de mensagens antigas (fluxo de confirmação removido)."""

    def __init__(self, acao: str, sessao_id: int, *, label: Optional[str] = None,
                 style=discord.ButtonStyle.secondary):
        super().__init__(discord.ui.Button(label=label or acao.capitalize(), style=style,
                                           custom_id=build_sessao_id(acao, sessao_id)))
        self.acao, self.sessao_id = acao, sessao_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["acao"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        await _seguro(interaction, handle_sessao_legado(interaction, self.acao, self.sessao_id))


class AvisoButton(discord.ui.DynamicItem[discord.ui.Button], template=AVISO_TEMPLATE):
    """Botão de mensagens antigas (aviso de horário removido)."""

    def __init__(self, acao: str, sessao_id: int, *, label: Optional[str] = None,
                 style=discord.ButtonStyle.secondary):
        super().__init__(discord.ui.Button(label=label or acao.capitalize(), style=style,
                                           custom_id=build_aviso_id(acao, sessao_id)))
        self.acao, self.sessao_id = acao, sessao_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["acao"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        await _responder(interaction, MSG_VERSAO_ANTERIOR)


DYNAMIC_ITEMS = (ChamadoButton, SessaoButton, AvisoButton)


def register_chamados_components(client: discord.Client) -> None:
    """Registra os DynamicItems persistentes (chamar no setup_hook)."""
    client.add_dynamic_items(*DYNAMIC_ITEMS)


# --------------------------------------------------------------------------
# Ajustar (ephemeral, após registrar)
# --------------------------------------------------------------------------
class AjusteModal(discord.ui.Modal, title="Ajustar duração"):
    def __init__(self, sessao: Sessao):
        super().__init__()
        self.sessao_id = sessao.id
        # instância própria (itens declarados na classe seriam compartilhados entre modais)
        self.duracao = discord.ui.TextInput(
            label="Duração registrada", placeholder="Ex.: 2h05, 45min, 1:30", max_length=20,
            default=timer.formatar_duracao(sessao.duracao_confirmada_seg or duracao_proposta(sessao)))
        self.add_item(self.duracao)

    async def on_submit(self, interaction: discord.Interaction):
        async def run():
            try:
                seg = timer.parse_duracao(str(self.duracao.value))
            except ValueError as e:
                raise ChamadoErro(str(e))
            await interaction.response.defer(ephemeral=True)
            s = await acao_ajustar(_store(), _jira, self.sessao_id, interaction.user.id, seg)
            await interaction.followup.send(
                f"Ajustado para {timer.formatar_duracao(s.duracao_confirmada_seg or seg)}",
                ephemeral=True)
            await refresh_panel(interaction.client, s.chamado_id)
        await _seguro(interaction, run())

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        logger.error("Erro no modal de ajuste", exc_info=error)
        await _responder(interaction, GENERIC_ERROR)


class AjusteView(discord.ui.View):
    """Ephemeral com o botão ✏️ Ajustar (não persistente; some em ~15 min)."""

    def __init__(self, sessao_id: int, user_id: int):
        super().__init__(timeout=900)
        self.sessao_id, self.user_id = sessao_id, user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    @discord.ui.button(label="✏️ Ajustar", style=discord.ButtonStyle.secondary)
    async def ajustar(self, interaction: discord.Interaction, button: discord.ui.Button):
        async def run():
            s = _store().get_sessao(self.sessao_id)
            if s is None or s.status != "enviada":
                raise ChamadoErro("Esta sessão não pode mais ser ajustada.")
            await interaction.response.send_modal(AjusteModal(s))
        await _seguro(interaction, run())


async def _avisar_registro(interaction: discord.Interaction, sessao: Optional[Sessao],
                           registrada: bool, prefixo: str = "⏸") -> None:
    """Ephemeral para quem clicou: registrou (com Ajustar) ou ficou pendente."""
    if sessao is None:
        return
    if registrada:
        await interaction.followup.send(
            f"{prefixo} {format_registradas(sessao)}",
            view=AjusteView(sessao.id, interaction.user.id), ephemeral=True)
    else:
        await interaction.followup.send(MSG_PENDENTE, ephemeral=True)


# --------------------------------------------------------------------------
# Handlers dos botões
# --------------------------------------------------------------------------
async def handle_chamado(interaction: discord.Interaction, acao: str, chamado_id: int) -> None:
    store = _store()
    acao = normalizar_acao("chamado", acao)
    chamado = _chamado_ou_erro(store, chamado_id)
    _exigir_responsavel(chamado, interaction.user.id)  # antes do defer: erro ephemeral direto
    await interaction.response.defer()
    now, uid = _agora(), interaction.user.id

    if acao == "alternar":
        res = await acao_alternar(store, _jira, chamado_id, uid, now)
        await _editar_card(interaction, chamado_id)
        if res.acao == "iniciou":
            if res.aviso:
                await _responder(interaction, res.aviso)
        else:
            await _avisar_registro(interaction, res.sessao, res.registrada)
    elif acao == "resolver":
        res = await acao_resolver(store, _jira, chamado_id, uid, now)
        await _editar_card(interaction, chamado_id)
        if res.erro_jira:
            await _responder(interaction, f"Não consegui marcar como resolvido no Jira: "
                                          f"{res.erro_jira} O chamado continua aberto.")
        else:
            await _anunciar_resolvido(interaction.client, res, interaction.user.display_name)
        await _avisar_registro(interaction, res.sessao, res.registrada,
                               prefixo="⏸" if res.erro_jira else "✅")


async def _anunciar_resolvido(client: discord.Client, res: ResolverResultado, nome: str) -> None:
    """Única mensagem pública: avisa o solicitante no tópico do chamado."""
    c = res.chamado
    if not c.thread_id:
        return
    try:
        thread = await obter_thread(client, c.thread_id)
        await thread.send(format_resolvido(c, res.total_seg, res.pendentes, nome),
                          allowed_mentions=so_usuario(c.solicitante_id))
    except Exception:
        logger.exception("Falha ao avisar a resolução do chamado %s no tópico", c.jira_key)


async def handle_sessao_legado(interaction: discord.Interaction, acao: str, sessao_id: int) -> None:
    """Botões ``sessao:*`` de mensagens antigas. Confirmar de sessão pendente registra."""
    store = _store()
    s = store.get_sessao(sessao_id)
    if acao != "confirmar" or s is None or s.status != "pendente":
        raise ChamadoErro(MSG_VERSAO_ANTERIOR)
    if s.discord_id != interaction.user.id:
        raise ChamadoErro(f"Só {mention(s.discord_id)} pode usar estes botões.")
    await interaction.response.defer()
    enviada = await acao_registrar(store, _jira, sessao_id)
    if enviada is None:
        await _responder(interaction, MSG_PENDENTE)
    else:
        try:
            await interaction.edit_original_response(
                content=f"{format_registradas(enviada)} ✅", view=None,
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass
    await refresh_panel(interaction.client, s.chamado_id)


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
        tarefa_url = f"{jira.base_url}/browse/{tarefa}" if tarefa else None
        embed = build_card_embed(
            key=issue.key, url=issue.url, solicitante_id=interaction.user.id,
            responsavel_id=responsavel.id, descricao=res.descricao, tarefa=tarefa,
            tarefa_url=tarefa_url, status_text=status_text_for(store, chamado),
            status=chamado.status, tipo=res.tipo_label, urgencia=res.urgencia_label)
        msg = await canal.send(content=mention(responsavel.id), embed=embed,
                               view=build_card_view(chamado),
                               allowed_mentions=so_usuario(responsavel.id))
        # tópico criado a partir da mensagem: thread.id == message.id
        store.vincular_thread(chamado.id, msg.id, msg.id)
    except Exception:
        logger.exception("Chamado %s criado no Jira, mas falhou ao postar o card", issue.key)
        await interaction.followup.send(
            f"O chamado **{issue.key}** foi criado no Jira ({issue.url}), mas não consegui postar "
            f"o card no Discord. Verifique as permissões do bot no canal de chamados.",
            ephemeral=True)
        return
    try:
        thread = await msg.create_thread(
            name=nome_topico(issue.key, res.tipo_label, tarefa, res.descricao),
            auto_archive_duration=10080)
    except Exception:
        logger.exception("Card do chamado %s postado, mas falhou ao criar o tópico", issue.key)
        res.avisos.append("⚠️ Não consegui criar o tópico de conversa (permissão de criar "
                          "tópicos públicos?).")
        thread = None
    if thread is not None and arquivos:
        try:
            files = [discord.File(io.BytesIO(dados), filename=nome) for nome, dados, _ in arquivos]
            await thread.send("📎 Anexos", files=files,
                              allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            logger.exception("Falha ao postar anexos do chamado %s", issue.key)
            res.avisos.append("⚠️ Não consegui postar os anexos no tópico.")
    texto = f"Chamado **{issue.key}** aberto: {msg.jump_url}"
    if res.avisos:
        texto += "\n" + "\n".join(res.avisos)
    await interaction.followup.send(texto[:2000], ephemeral=True)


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

    async def _atualizar_card(self, chamado_id: int) -> None:
        await refresh_panel(self.bot, chamado_id)

    async def _tick(self):
        try:
            await processar_cortes(_store(), _jira, _agora(), self._atualizar_card)
        except Exception:
            logger.exception("Falha no ciclo de cortes de chamados")


def register_chamados_loop(bot: discord.Client) -> CortesRunner:
    runner = CortesRunner(bot)
    runner.start()
    bot.chamados_cortes = runner  # type: ignore[attr-defined]  # evita GC
    return runner
