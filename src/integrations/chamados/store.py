"""Persistência (SQLite) de chamados, sessões de trabalho e usuários.

Métodos síncronos (use `asyncio.to_thread` no event loop). Datas em ISO UTC no banco e
datetimes aware (UTC) nas dataclasses.
"""

import logging
import os
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from src.config import settings
from src.integrations.chamados import timer

logger = logging.getLogger(__name__)

STATUS_CHAMADO = ("aberto", "em_andamento", "pausado", "resolvido")
STATUS_SESSAO = ("aberta", "pendente", "enviada", "descartada")

SCHEMA = """
CREATE TABLE IF NOT EXISTS usuarios (
    discord_id INTEGER PRIMARY KEY,
    jira_account_id TEXT,
    jira_nome TEXT,
    horario_saida TEXT NOT NULL DEFAULT '17:00',
    atualizado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chamados (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    jira_key TEXT NOT NULL UNIQUE,
    jira_url TEXT,
    thread_id INTEGER UNIQUE,
    mensagem_id INTEGER,
    solicitante_id INTEGER NOT NULL,
    responsavel_id INTEGER,
    titulo TEXT NOT NULL,
    tarefa_relacionada TEXT,
    status TEXT NOT NULL DEFAULT 'aberto'
        CHECK (status IN ('aberto','em_andamento','pausado','resolvido')),
    criado_em TEXT NOT NULL,
    resolvido_em TEXT,
    tipo TEXT,
    urgencia TEXT
);
CREATE TABLE IF NOT EXISTS sessoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chamado_id INTEGER NOT NULL REFERENCES chamados(id),
    discord_id INTEGER NOT NULL,
    inicio TEXT NOT NULL,
    fim TEXT,
    corte TEXT NOT NULL,
    aviso_em TEXT,
    duracao_confirmada_seg INTEGER,
    status TEXT NOT NULL DEFAULT 'aberta'
        CHECK (status IN ('aberta','pendente','enviada','descartada')),
    auto_pausada INTEGER NOT NULL DEFAULT 0,
    worklog_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessoes_chamado ON sessoes(chamado_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_sessao_aberta_chamado
    ON sessoes(chamado_id) WHERE status = 'aberta';
CREATE UNIQUE INDEX IF NOT EXISTS uq_sessao_aberta_pessoa
    ON sessoes(discord_id) WHERE status = 'aberta';
"""


class TransicaoInvalida(Exception):
    """Mudança de estado não permitida (ou registro inexistente)."""


class SessaoJaAberta(Exception):
    """Já existe sessão aberta (no mesmo chamado ou da mesma pessoa em outro)."""

    def __init__(self, chamado: "Chamado", sessao: "Sessao", mesmo_chamado: bool):
        self.chamado = chamado          # chamado que está com a sessão aberta (o conflitante)
        self.sessao = sessao
        self.mesmo_chamado = mesmo_chamado
        super().__init__(f"Já existe uma sessão aberta no chamado {chamado.jira_key}")


@dataclass(frozen=True)
class Usuario:
    discord_id: int
    jira_account_id: Optional[str]
    jira_nome: Optional[str]
    horario_saida: str
    atualizado_em: datetime


@dataclass(frozen=True)
class Chamado:
    id: int
    jira_key: str
    jira_url: Optional[str]
    thread_id: Optional[int]
    mensagem_id: Optional[int]
    solicitante_id: int
    responsavel_id: Optional[int]
    titulo: str
    tarefa_relacionada: Optional[str]
    status: str
    criado_em: datetime
    resolvido_em: Optional[datetime]
    tipo: Optional[str] = None
    urgencia: Optional[str] = None


@dataclass(frozen=True)
class Sessao:
    id: int
    chamado_id: int
    discord_id: int
    inicio: datetime
    fim: Optional[datetime]
    corte: datetime
    aviso_em: Optional[datetime]
    duracao_confirmada_seg: Optional[int]
    status: str
    auto_pausada: bool
    worklog_id: Optional[str]

    @property
    def duracao_seg(self) -> Optional[int]:
        """Duração bruta (fim - início); None se ainda aberta."""
        return None if self.fim is None else timer.duracao_segundos(self.inicio, self.fim)


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("datetime precisa ser aware (com fuso)")
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return _utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dt(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _agora() -> datetime:
    return datetime.now(timezone.utc)


def _usuario(r: sqlite3.Row) -> Usuario:
    return Usuario(r["discord_id"], r["jira_account_id"], r["jira_nome"], r["horario_saida"],
                   _dt(r["atualizado_em"]))


def _chamado(r: sqlite3.Row) -> Chamado:
    return Chamado(
        id=r["id"], jira_key=r["jira_key"], jira_url=r["jira_url"], thread_id=r["thread_id"],
        mensagem_id=r["mensagem_id"], solicitante_id=r["solicitante_id"],
        responsavel_id=r["responsavel_id"], titulo=r["titulo"],
        tarefa_relacionada=r["tarefa_relacionada"], status=r["status"],
        criado_em=_dt(r["criado_em"]), resolvido_em=_dt(r["resolvido_em"]),
        tipo=r["tipo"], urgencia=r["urgencia"],
    )


def _sessao(r: sqlite3.Row) -> Sessao:
    return Sessao(
        id=r["id"], chamado_id=r["chamado_id"], discord_id=r["discord_id"],
        inicio=_dt(r["inicio"]), fim=_dt(r["fim"]), corte=_dt(r["corte"]),
        aviso_em=_dt(r["aviso_em"]), duracao_confirmada_seg=r["duracao_confirmada_seg"],
        status=r["status"], auto_pausada=bool(r["auto_pausada"]), worklog_id=r["worklog_id"],
    )


class ChamadosStore:
    def __init__(self, path: str):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            if path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.executescript(SCHEMA)
            self._migrar()

    def _migrar(self) -> None:
        """Migração idempotente: acrescenta colunas novas em bancos já existentes."""
        existentes = {r["name"] for r in self._db.execute("PRAGMA table_info(chamados)")}
        for coluna in ("tipo", "urgencia"):
            if coluna not in existentes:
                self._db.execute(f"ALTER TABLE chamados ADD COLUMN {coluna} TEXT")
        self._db.commit()

    # ---- helpers ----------------------------------------------------------------
    def _one(self, sql: str, params: tuple = ()) -> Optional[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, params).fetchone()

    def _all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def _sessao_ou_erro(self, sessao_id: int) -> Sessao:
        r = self._one("SELECT * FROM sessoes WHERE id=?", (sessao_id,))
        if r is None:
            raise TransicaoInvalida(f"Sessão {sessao_id} não existe")
        return _sessao(r)

    def _exigir(self, sessao: Sessao, *permitidos: str, acao: str) -> None:
        if sessao.status not in permitidos:
            raise TransicaoInvalida(
                f"Não é possível {acao} a sessão {sessao.id} no status '{sessao.status}'")

    # ---- usuários ---------------------------------------------------------------
    def upsert_usuario(self, discord_id: int, jira_account_id: Optional[str] = None,
                       jira_nome: Optional[str] = None, horario_saida: Optional[str] = None,
                       now: Optional[datetime] = None) -> Usuario:
        """Cria/atualiza. Campos None preservam o valor atual (padrão do horário: 17:00)."""
        if horario_saida is not None:
            horario_saida = timer.normalizar_horario(horario_saida)
        with self._lock, self._db:
            atual = self._one("SELECT * FROM usuarios WHERE discord_id=?", (discord_id,))
            ts = _iso(now or _agora())
            if atual is None:
                self._db.execute(
                    "INSERT INTO usuarios(discord_id,jira_account_id,jira_nome,horario_saida,atualizado_em)"
                    " VALUES (?,?,?,?,?)",
                    (discord_id, jira_account_id, jira_nome,
                     horario_saida or timer.HORARIO_SAIDA_PADRAO, ts))
            else:
                self._db.execute(
                    "UPDATE usuarios SET jira_account_id=?, jira_nome=?, horario_saida=?, atualizado_em=?"
                    " WHERE discord_id=?",
                    (jira_account_id if jira_account_id is not None else atual["jira_account_id"],
                     jira_nome if jira_nome is not None else atual["jira_nome"],
                     horario_saida or atual["horario_saida"], ts, discord_id))
        return self.get_usuario(discord_id)

    def get_usuario(self, discord_id: int) -> Optional[Usuario]:
        r = self._one("SELECT * FROM usuarios WHERE discord_id=?", (discord_id,))
        return _usuario(r) if r else None

    def listar_usuarios(self) -> list[Usuario]:
        """Todos os usuários cadastrados, ordenados por nome Jira (sem nome por último)."""
        return [_usuario(r) for r in self._all(
            "SELECT * FROM usuarios ORDER BY jira_nome IS NULL, jira_nome COLLATE NOCASE,"
            " discord_id")]

    def remover_usuario(self, discord_id: int) -> bool:
        """Remove o cadastro; True se existia."""
        with self._lock, self._db:
            cur = self._db.execute("DELETE FROM usuarios WHERE discord_id=?", (discord_id,))
            return cur.rowcount > 0

    # ---- chamados ---------------------------------------------------------------
    def criar_chamado(self, jira_key: str, solicitante_id: int, titulo: str,
                      jira_url: Optional[str] = None, thread_id: Optional[int] = None,
                      mensagem_id: Optional[int] = None, responsavel_id: Optional[int] = None,
                      tarefa_relacionada: Optional[str] = None,
                      now: Optional[datetime] = None,
                      tipo: Optional[str] = None,
                      urgencia: Optional[str] = None) -> Chamado:
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT INTO chamados(jira_key,jira_url,thread_id,mensagem_id,solicitante_id,"
                "responsavel_id,titulo,tarefa_relacionada,status,criado_em,tipo,urgencia)"
                " VALUES (?,?,?,?,?,?,?,?,'aberto',?,?,?)",
                (jira_key, jira_url, thread_id, mensagem_id, solicitante_id, responsavel_id,
                 titulo, tarefa_relacionada, _iso(now or _agora()), tipo, urgencia))
            return self.get_chamado(cur.lastrowid)

    def vincular_thread(self, chamado_id: int, thread_id: int,
                        mensagem_id: Optional[int] = None) -> Chamado:
        """Grava o tópico/mensagem depois de criados (o chamado nasce antes do tópico)."""
        with self._lock, self._db:
            self._db.execute("UPDATE chamados SET thread_id=?, mensagem_id=COALESCE(?, mensagem_id)"
                             " WHERE id=?", (thread_id, mensagem_id, chamado_id))
        return self._chamado_ou_erro(chamado_id)

    def get_chamado(self, chamado_id: int) -> Optional[Chamado]:
        r = self._one("SELECT * FROM chamados WHERE id=?", (chamado_id,))
        return _chamado(r) if r else None

    def get_chamado_por_thread(self, thread_id: int) -> Optional[Chamado]:
        r = self._one("SELECT * FROM chamados WHERE thread_id=?", (thread_id,))
        return _chamado(r) if r else None

    def get_chamado_por_jira_key(self, jira_key: str) -> Optional[Chamado]:
        r = self._one("SELECT * FROM chamados WHERE jira_key=?", (jira_key,))
        return _chamado(r) if r else None

    def _chamado_ou_erro(self, chamado_id: int) -> Chamado:
        c = self.get_chamado(chamado_id)
        if c is None:
            raise TransicaoInvalida(f"Chamado {chamado_id} não existe")
        return c

    def atualizar_status(self, chamado_id: int, status: str,
                         now: Optional[datetime] = None) -> Chamado:
        """Muda o status. 'resolvido' exige que não haja sessão aberta; só pode sair de
        'resolvido' para 'aberto' (reabrir)."""
        if status not in STATUS_CHAMADO:
            raise TransicaoInvalida(f"Status de chamado inválido: {status!r}")
        with self._lock, self._db:
            c = self._chamado_ou_erro(chamado_id)
            if c.status == "resolvido" and status not in ("resolvido", "aberto"):
                raise TransicaoInvalida("Chamado resolvido só pode ser reaberto")
            if status == "resolvido" and self.sessao_aberta_do_chamado(chamado_id):
                raise TransicaoInvalida("Pause a sessão aberta antes de resolver o chamado")
            resolvido_em = _iso(now or _agora()) if status == "resolvido" else None
            self._db.execute("UPDATE chamados SET status=?, resolvido_em=? WHERE id=?",
                             (status, resolvido_em, chamado_id))
        return self._chamado_ou_erro(chamado_id)

    # ---- sessões ----------------------------------------------------------------
    def iniciar_sessao(self, chamado_id: int, discord_id: int, now: datetime) -> Sessao:
        """Abre sessão (corte calculado pelo horário de saída do usuário).

        Levanta `SessaoJaAberta` se o chamado já tem sessão aberta ou se a pessoa já tem
        uma aberta em qualquer chamado. Chamado vira 'em_andamento'.
        """
        with self._lock, self._db:
            c = self._chamado_ou_erro(chamado_id)
            if c.status == "resolvido":
                raise TransicaoInvalida("Chamado resolvido não aceita novas sessões")
            existente = self.sessao_aberta_do_chamado(chamado_id)
            if existente:
                raise SessaoJaAberta(c, existente, mesmo_chamado=True)
            da_pessoa = self.sessao_aberta_da_pessoa(discord_id)
            if da_pessoa:
                raise SessaoJaAberta(self._chamado_ou_erro(da_pessoa.chamado_id), da_pessoa,
                                     mesmo_chamado=False)
            u = self.get_usuario(discord_id)
            corte = timer.calcular_corte(now, u.horario_saida if u else timer.HORARIO_SAIDA_PADRAO)
            try:
                cur = self._db.execute(
                    "INSERT INTO sessoes(chamado_id,discord_id,inicio,corte,status)"
                    " VALUES (?,?,?,?, 'aberta')", (chamado_id, discord_id, _iso(now), _iso(corte)))
            except sqlite3.IntegrityError as e:  # índices parciais garantem a unicidade
                raise TransicaoInvalida("Sessão aberta já existe") from e
            self._db.execute("UPDATE chamados SET status='em_andamento' WHERE id=?", (chamado_id,))
            return self._sessao_ou_erro(cur.lastrowid)

    def pausar_sessao(self, sessao_id: int, fim: datetime, auto: bool = False) -> Sessao:
        """aberta -> pendente (aguardando confirmação). `fim` é limitado a >= início."""
        with self._lock, self._db:
            s = self._sessao_ou_erro(sessao_id)
            self._exigir(s, "aberta", acao="pausar")
            fim = max(_utc(fim), s.inicio)
            self._db.execute("UPDATE sessoes SET fim=?, status='pendente', auto_pausada=? WHERE id=?",
                             (_iso(fim), int(auto), sessao_id))
            self._db.execute("UPDATE chamados SET status='pausado' WHERE id=? AND status!='resolvido'",
                             (s.chamado_id,))
            return self._sessao_ou_erro(sessao_id)

    def continuar_sessao(self, sessao_id: int, now: datetime) -> Sessao:
        """Adia: limpa o aviso e define corte = now + 2h."""
        with self._lock, self._db:
            s = self._sessao_ou_erro(sessao_id)
            self._exigir(s, "aberta", acao="continuar")
            self._db.execute("UPDATE sessoes SET aviso_em=NULL, corte=? WHERE id=?",
                             (_iso(timer.corte_apos_continuar(now)), sessao_id))
            return self._sessao_ou_erro(sessao_id)

    def marcar_avisada(self, sessao_id: int, now: datetime) -> Sessao:
        with self._lock, self._db:
            s = self._sessao_ou_erro(sessao_id)
            self._exigir(s, "aberta", acao="avisar")
            self._db.execute("UPDATE sessoes SET aviso_em=? WHERE id=?", (_iso(now), sessao_id))
            return self._sessao_ou_erro(sessao_id)

    def confirmar_sessao(self, sessao_id: int, duracao_seg: int) -> Sessao:
        """Fixa a duração a enviar (sessão segue 'pendente' até `marcar_enviada`).
        Pode ser chamada de novo para reajustar."""
        timer.validar_duracao(duracao_seg)
        with self._lock, self._db:
            s = self._sessao_ou_erro(sessao_id)
            self._exigir(s, "pendente", acao="confirmar")
            self._db.execute("UPDATE sessoes SET duracao_confirmada_seg=? WHERE id=?",
                             (int(duracao_seg), sessao_id))
            return self._sessao_ou_erro(sessao_id)

    def marcar_enviada(self, sessao_id: int, worklog_id: str) -> Sessao:
        """pendente (já confirmada) -> enviada."""
        with self._lock, self._db:
            s = self._sessao_ou_erro(sessao_id)
            self._exigir(s, "pendente", acao="enviar")
            if s.duracao_confirmada_seg is None:
                raise TransicaoInvalida(f"Sessão {sessao_id} ainda não foi confirmada")
            self._db.execute("UPDATE sessoes SET status='enviada', worklog_id=? WHERE id=?",
                             (str(worklog_id), sessao_id))
            return self._sessao_ou_erro(sessao_id)

    def descartar_sessao(self, sessao_id: int) -> Sessao:
        """aberta|pendente -> descartada (não vai ao Jira)."""
        with self._lock, self._db:
            s = self._sessao_ou_erro(sessao_id)
            self._exigir(s, "aberta", "pendente", acao="descartar")
            self._db.execute("UPDATE sessoes SET status='descartada' WHERE id=?", (sessao_id,))
            return self._sessao_ou_erro(sessao_id)

    # ---- consultas de sessões ---------------------------------------------------
    def get_sessao(self, sessao_id: int) -> Optional[Sessao]:
        r = self._one("SELECT * FROM sessoes WHERE id=?", (sessao_id,))
        return _sessao(r) if r else None

    def sessao_aberta_do_chamado(self, chamado_id: int) -> Optional[Sessao]:
        r = self._one("SELECT * FROM sessoes WHERE chamado_id=? AND status='aberta'", (chamado_id,))
        return _sessao(r) if r else None

    def sessao_aberta_da_pessoa(self, discord_id: int) -> Optional[Sessao]:
        r = self._one("SELECT * FROM sessoes WHERE discord_id=? AND status='aberta'", (discord_id,))
        return _sessao(r) if r else None

    def sessoes_pendentes_do_chamado(self, chamado_id: int) -> list[Sessao]:
        return [_sessao(r) for r in self._all(
            "SELECT * FROM sessoes WHERE chamado_id=? AND status='pendente' ORDER BY inicio, id",
            (chamado_id,))]

    def sessoes_abertas(self) -> list[Sessao]:
        """Todas as sessões abertas (entrada do loop de avisos/auto-pausa)."""
        return [_sessao(r) for r in self._all(
            "SELECT * FROM sessoes WHERE status='aberta' ORDER BY inicio, id")]

    def sessoes_do_chamado(self, chamado_id: int) -> list[Sessao]:
        return [_sessao(r) for r in self._all(
            "SELECT * FROM sessoes WHERE chamado_id=? ORDER BY inicio, id", (chamado_id,))]

    def total_segundos_enviados(self, chamado_id: int) -> int:
        r = self._one("SELECT COALESCE(SUM(duracao_confirmada_seg),0) AS t FROM sessoes"
                      " WHERE chamado_id=? AND status='enviada'", (chamado_id,))
        return int(r["t"])


def _resolve_db_path(path: str) -> str:
    """Usa `path` se o diretório for gravável; senão cai para data/chamados.db (dev local)."""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.access(os.path.dirname(path) or ".", os.W_OK):
            return path
    except OSError:
        pass
    logger.warning("CHAMADOS_DB_PATH %s não gravável; usando data/chamados.db", path)
    os.makedirs("data", exist_ok=True)
    return os.path.join("data", "chamados.db")


def default_db_path() -> str:
    """CHAMADOS_DB_PATH, ou chamados.db ao lado do db do GitHub (padrão /data/chamados.db)."""
    env = os.environ.get("CHAMADOS_DB_PATH")
    if env:
        return env
    pasta = os.path.dirname(settings.github_db_path) or "."
    return os.path.join(pasta, "chamados.db")


_store: Optional[ChamadosStore] = None
_store_lock = threading.Lock()


def get_chamados_store() -> ChamadosStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = ChamadosStore(_resolve_db_path(default_db_path()))
        return _store
