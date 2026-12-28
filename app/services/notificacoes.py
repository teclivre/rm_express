"""
Gerenciador de notificações em tempo real via SSE (Server-Sent Events).

Permite que o portal da empresa notifique instantaneamente o portal do profissional
quando uma nova vaga é publicada, disparando um popup no dashboard do profissional.
"""

import asyncio
import json
import logging
from typing import Dict, Set, Any
from fastapi import Request
from fastapi.responses import StreamingResponse

logger = logging.getLogger(__name__)


class NotificationManager:
    """
    Gerencia conexões SSE ativas e dispacha eventos para profissionais conectados.
    """

    def __init__(self):
        # Filas de eventos por conexão SSE (uma fila por cliente conectado)
        self._queues: Dict[str, asyncio.Queue] = {}
        self._lock = asyncio.Lock()

    async def register(self, client_id: str) -> asyncio.Queue:
        """Registra uma nova conexão SSE e retorna sua fila de eventos."""
        async with self._lock:
            queue: asyncio.Queue = asyncio.Queue()
            self._queues[client_id] = queue
            logger.info(f"SSE conectado: {client_id} (total: {len(self._queues)})")
            return queue

    async def unregister(self, client_id: str):
        """Remove uma conexão SSE."""
        async with self._lock:
            if client_id in self._queues:
                del self._queues[client_id]
                logger.info(f"SSE desconectado: {client_id} (total: {len(self._queues)})")

    async def broadcast(self, event_type: str, data: dict):
        """
        Envia um evento para todas as conexões SSE ativas.
        """
        message = json.dumps({"type": event_type, "data": data}, ensure_ascii=False)
        payload = f"data: {message}\n\n"

        async with self._lock:
            queues = list(self._queues.values())

        for queue in queues:
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                logger.warning(f"Fila SSE cheia, descartando evento para um cliente")

    def sse_response(self, client_id: str, queue: asyncio.Queue) -> StreamingResponse:
        """Cria uma resposta SSE para o cliente."""

        async def event_generator():
            try:
                # Envia evento de conexão estabelecida
                yield f"data: {json.dumps({'type': 'connected', 'data': {'client_id': client_id}}, ensure_ascii=False)}\n\n"

                while True:
                    # Aguarda próximo evento na fila
                    payload = await queue.get()
                    yield payload
            except asyncio.CancelledError:
                # Cliente desconectou
                pass
            finally:
                await self.unregister(client_id)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",  # desativa buffer do nginx
            },
        )


# Instância global do gerenciador
notification_manager = NotificationManager()


async def notificar_nova_vaga(vaga_id: int, empresa_id: int, titulo: str, local: str, data_vaga: str, valor_total: float):
    """
    Dispara notificação de nova vaga para todos os profissionais conectados via SSE.
    """
    await notification_manager.broadcast(
        "nova_vaga",
        {
            "vaga_id": vaga_id,
            "empresa_id": empresa_id,
            "titulo": titulo,
            "local": local,
            "data_vaga": data_vaga,
            "valor_total": valor_total,
        },
    )
