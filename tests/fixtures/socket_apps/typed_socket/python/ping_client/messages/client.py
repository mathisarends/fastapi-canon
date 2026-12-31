from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ping_client.context import Context


class MessagesClient:
    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx
        self.health = ctx.websocket.messages.health
        self.ping = ctx.websocket.messages.ping
        self.session = ctx.websocket.messages.session

    def ping_url(
        self,
    ) -> str:
        return self._ctx.socket_url(
            "messages.ping",
            {},
        )

    def session_url(
        self,
    ) -> str:
        return self._ctx.socket_url(
            "messages.session",
            {},
        )
