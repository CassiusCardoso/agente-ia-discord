"""Distribui eventos novos para os clientes SSE conectados (em memória, 1 réplica)."""

import asyncio


class EventBroker:
    def __init__(self):
        self._queues: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._queues.discard(queue)

    def publish(self, event: dict) -> None:
        for queue in self._queues:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass  # cliente lento: descarta; ele recupera via Last-Event-ID


broker = EventBroker()
