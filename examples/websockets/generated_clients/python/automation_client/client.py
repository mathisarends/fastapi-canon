from __future__ import annotations

from typing import Self

from .browser import BrowserClient
from .context import Context
from .tasks import TasksClient
from .transport.auth import ClientAuth
from .transport.websocket.client import WebSocketAdapter, WebSocketOptions


class AutomationClient:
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
        self.browser = BrowserClient(self._ctx)
        self.tasks = TasksClient(self._ctx)

    async def aclose(self) -> None:
        await self._ctx.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()
