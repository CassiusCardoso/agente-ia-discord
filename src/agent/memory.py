"""Expiração de threads da memória curta do agente (Fase 2).

Conceito-Chave para a Certificação Oracle:
- Memória curta = histórico da conversa guardado pelo checkpointer, por `thread_id`.
  O `InMemorySaver` vive na RAM e nunca esquece sozinho: num bot que roda por dias, cada
  thread/DM nova ocupa memória para sempre. Aqui registramos o último uso de cada thread
  e apagamos as inativas há mais de `ttl_hours`.
- Limitação: o registro de "último uso" também vive na RAM. Num restart tudo é perdido
  (checkpointer incluso), então não há thread "órfã" que o TTL deixe de enxergar.
"""

import logging
import time
from typing import Callable, Dict, List

logger = logging.getLogger("agent.memory")


class ThreadExpiry:
    """Rastreia o último uso de cada thread e apaga as inativas do checkpointer."""

    def __init__(
        self,
        checkpointer,
        ttl_hours: float,
        sweep_interval_s: float = 600.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.checkpointer = checkpointer
        self.ttl_s = ttl_hours * 3600.0
        self.sweep_interval_s = sweep_interval_s
        self._clock = clock
        self._last_used: Dict[str, float] = {}
        self._last_sweep = clock()

    def touch(self, thread_id: str) -> None:
        """Registra que a thread foi usada agora."""
        self._last_used[thread_id] = self._clock()

    def forget(self, thread_id: str) -> None:
        """Apaga a thread do checkpointer e do registro (ex.: estado possivelmente corrompido)."""
        self._last_used.pop(thread_id, None)
        try:
            self.checkpointer.delete_thread(thread_id)
        except Exception:
            logger.exception("Falha ao apagar a thread %s do checkpointer", thread_id)

    def sweep(self) -> List[str]:
        """Apaga as threads inativas há mais que o TTL. Retorna os ids removidos."""
        now = self._clock()
        self._last_sweep = now
        expired = [t for t, last in self._last_used.items() if now - last > self.ttl_s]
        for thread_id in expired:
            self.forget(thread_id)
        if expired:
            logger.info("threads_expiradas count=%d restantes=%d", len(expired), len(self._last_used))
        return expired

    def maybe_sweep(self) -> List[str]:
        """Faz o `sweep` no máximo 1x a cada `sweep_interval_s` (barato de chamar a cada mensagem)."""
        if self._clock() - self._last_sweep < self.sweep_interval_s:
            return []
        return self.sweep()

    def __len__(self) -> int:
        return len(self._last_used)
