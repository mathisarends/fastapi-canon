from contextlib import AbstractAsyncContextManager

from ping_client.transport.contracts import Ping, Pong
from ping_client.transport.websocket.internal import WebSocketClientCore
from ping_client.transport.websocket.routes import MESSAGES_HEALTH
from ping_client.transport.websocket.sockets import (
    SOCKETS,
    Socket,
    SocketName,
    open_socket,
    resolve_socket_endpoint,
)


class Messages:
    def __init__(self, core: WebSocketClientCore) -> None:
        self._core = core

    async def health(self) -> bool:
        return await self._core.request(
            MESSAGES_HEALTH,
        )

    def ping(self) -> AbstractAsyncContextManager[Socket[Pong, Ping]]:
        return open_socket(
            resolve_socket_endpoint(
                SOCKETS[SocketName.MESSAGES_PING],
                self._core.variables,
            ),
            self._core.socket_opener,
        )

    def session(self) -> AbstractAsyncContextManager[Socket[Pong, Ping]]:
        return open_socket(
            resolve_socket_endpoint(
                SOCKETS[SocketName.MESSAGES_SESSION],
                self._core.variables,
            ),
            self._core.socket_opener,
        )
