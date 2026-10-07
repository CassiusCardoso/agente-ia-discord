"""Limite de mensagens por usuário (janela deslizante em memória).

Conceito-Chave para a Certificação Oracle e Segurança em IA Generativa:
- Execução fugitiva / abuso de custo (Aula 5, ameaça 5):
  cada mensagem que chega ao agente vira 1+ chamadas pagas ao LLM. Sem teto por usuário,
  um laço de script (ou um colega empolgado) gasta o crédito do mês em minutos.
- Janela deslizante (sliding window log): guarda o instante de cada mensagem aceita e
  só conta as que ainda estão dentro da janela. É mais justa que "N por minuto-relógio",
  que permite rajada dupla na virada do minuto.
- Em memória, thread-safe, sem dependências. Perde o estado no restart e não é
  compartilhado entre instâncias (ver docs/arquitetura_llm/fase4_guardrails.md).
"""

import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, Hashable, Tuple


class SlidingWindowRateLimiter:
    """Permite até `max_events` eventos por chave dentro de `window_s` segundos."""

    def __init__(
        self,
        max_events: int,
        window_s: float,
        clock: Callable[[], float] = time.monotonic,
        cleanup_every: int = 256,
    ):
        if max_events < 1 or window_s <= 0:
            raise ValueError("max_events deve ser >= 1 e window_s > 0")
        self.max_events = max_events
        self.window_s = window_s
        self._clock = clock  # injetável: os testes avançam o tempo sem sleep real
        self._cleanup_every = cleanup_every
        self._lock = threading.Lock()
        self._events: Dict[Hashable, Deque[float]] = {}
        self._calls_since_cleanup = 0

    def _prune(self, dq: Deque[float], now: float) -> None:
        limit = now - self.window_s
        while dq and dq[0] <= limit:
            dq.popleft()

    def _cleanup(self, now: float) -> None:
        """Remove usuários sem eventos na janela (evita o dicionário crescer para sempre)."""
        for key in list(self._events):
            dq = self._events[key]
            self._prune(dq, now)
            if not dq:
                del self._events[key]

    def check(self, key: Hashable) -> Tuple[bool, float]:
        """Registra a tentativa se houver cota.

        Retorna (permitido, segundos_ate_liberar). Mensagem bloqueada NÃO consome cota,
        então insistir não prolonga o bloqueio.
        """
        with self._lock:
            now = self._clock()
            self._calls_since_cleanup += 1
            if self._calls_since_cleanup >= self._cleanup_every:
                self._calls_since_cleanup = 0
                self._cleanup(now)

            dq = self._events.setdefault(key, deque())
            self._prune(dq, now)
            if len(dq) < self.max_events:
                dq.append(now)
                return True, 0.0
            retry_after = max(0.0, dq[0] + self.window_s - now)
            return False, retry_after

    def tracked_keys(self) -> int:
        """Quantidade de usuários atualmente rastreados (para testes/diagnóstico)."""
        with self._lock:
            return len(self._events)
