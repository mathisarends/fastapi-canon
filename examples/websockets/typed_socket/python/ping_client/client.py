from __future__ import annotations

from typing import Self

from .context import Context
from .messages import MessagesClient
from .transport import ClientAuth
from .transport.websocket import WebSocketAdapter, WebSocketOptions


class TypedSocketClient:
    def __init__(
        self,
        base_url: str,
        *,
        auth: ClientAuth | None = None,
        websocket: WebSocketOptions | WebSocketAdapter | None = None,
    ) -> None:
        self._ctx = Context(
            base_url,
            auth,
            websocket=websocket,
        )
        self.messages = MessagesClient(self._ctx)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._ctx.aclose()
