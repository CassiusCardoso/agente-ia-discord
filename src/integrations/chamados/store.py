"""Persistência (SQLite) de chamados e usuários.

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

logger = logging.getLogger(__name__)

STATUS_CHAMADO = ("aberto", "resolvido")

SCHEMA = """
CREATE TABLE IF NOT EXISTS usuarios (
    discord_id INTEGER PRIMARY KEY,
    jira_account_id TEXT,
    jira_nome TEXT,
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
        CHECK (status IN ('aberto','resolvido')),
    criado_em TEXT NOT NULL,
    resolvido_em TEXT,
    tipo TEXT,
    urgencia TEXT
);
"""


class TransicaoInvalida(Exception):
    """Mudança de estado não permitida (ou registro inexistente)."""


@dataclass(frozen=True)
class Usuario:
    discord_id: int
    jira_account_id: Optional[str]
    jira_nome: Optional[str]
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
    return Usuario(r["discord_id"], r["jira_account_id"], r["jira_nome"], _dt(r["atualizado_em"]))


def _chamado(r: sqlite3.Row) -> Chamado:
    return Chamado(
        id=r["id"], jira_key=r["jira_key"], jira_url=r["jira_url"], thread_id=r["thread_id"],
        mensagem_id=r["mensagem_id"], solicitante_id=r["solicitante_id"],
        responsavel_id=r["responsavel_id"], titulo=r["titulo"],
        tarefa_relacionada=r["tarefa_relacionada"], status=r["status"],
        criado_em=_dt(r["criado_em"]), resolvido_em=_dt(r["resolvido_em"]),
        tipo=r["tipo"], urgencia=r["urgencia"],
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
        """Migração idempotente: acrescenta colunas novas e apaga os dados do cronômetro
        (removido) em bancos já existentes."""
        existentes = {r["name"] for r in self._db.execute("PRAGMA table_info(chamados)")}
        for coluna in ("tipo", "urgencia"):
            if coluna not in existentes:
                self._db.execute(f"ALTER TABLE chamados ADD COLUMN {coluna} TEXT")
        self._db.execute("DROP TABLE IF EXISTS sessoes")
        if "horario_saida" in {r["name"] for r in self._db.execute("PRAGMA table_info(usuarios)")}:
            self._db.execute("ALTER TABLE usuarios DROP COLUMN horario_saida")
        self._db.execute("UPDATE chamados SET status='aberto'"
                         " WHERE status IN ('em_andamento','pausado')")
        self._db.commit()

    # ---- helpers ----------------------------------------------------------------
    def _one(self, sql: str, params: tuple = ()) -> Optional[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, params).fetchone()

    def _all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    # ---- usuários ---------------------------------------------------------------
    def upsert_usuario(self, discord_id: int, jira_account_id: Optional[str] = None,
                       jira_nome: Optional[str] = None,
                       now: Optional[datetime] = None) -> Usuario:
        """Cria/atualiza. Campos None preservam o valor atual."""
        with self._lock, self._db:
            atual = self._one("SELECT * FROM usuarios WHERE discord_id=?", (discord_id,))
            ts = _iso(now or _agora())
            if atual is None:
                self._db.execute(
                    "INSERT INTO usuarios(discord_id,jira_account_id,jira_nome,atualizado_em)"
                    " VALUES (?,?,?,?)", (discord_id, jira_account_id, jira_nome, ts))
            else:
                self._db.execute(
                    "UPDATE usuarios SET jira_account_id=?, jira_nome=?, atualizado_em=?"
                    " WHERE discord_id=?",
                    (jira_account_id if jira_account_id is not None else atual["jira_account_id"],
                     jira_nome if jira_nome is not None else atual["jira_nome"], ts, discord_id))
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
        """Muda o status entre 'aberto' e 'resolvido' (reabrir limpa `resolvido_em`)."""
        if status not in STATUS_CHAMADO:
            raise TransicaoInvalida(f"Status de chamado inválido: {status!r}")
        with self._lock, self._db:
            self._chamado_ou_erro(chamado_id)
            resolvido_em = _iso(now or _agora()) if status == "resolvido" else None
            self._db.execute("UPDATE chamados SET status=?, resolvido_em=? WHERE id=?",
                             (status, resolvido_em, chamado_id))
        return self._chamado_ou_erro(chamado_id)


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
