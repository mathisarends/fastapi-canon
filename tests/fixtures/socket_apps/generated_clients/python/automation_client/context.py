from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import cast

from .transport import ClientAuth
from .transport.auth import AuthSession
from .transport.websocket import (
    ConnectionName,
    WebSocketAdapter,
    WebSocketClient,
    WebSocketOptions,
)
from .transport.websocket.client import socket_variables
from .transport.websocket.internal import ClientConnection
from .transport.websocket.sockets import SOCKETS, SocketName, resolve_socket_endpoint


class Context:
    def __init__(
        self,
        base_url: str,
        auth: ClientAuth | None,
        *,
        websocket: WebSocketOptions | WebSocketAdapter | None,
    ) -> None:
        self._close_task: asyncio.Task[None] | None = None
        self.auth = AuthSession(auth)
        self._adapter: WebSocketAdapter | None = None
        self._websocket_options = WebSocketOptions()
        if websocket is not None:
            if "transports" in websocket:
                self._adapter = cast(WebSocketAdapter, websocket).copy()
                if "middleware" in self._adapter:
                    self._adapter["middleware"] = tuple(self._adapter["middleware"])
            else:
                self._websocket_options = websocket.copy()
        if "middleware" in self._websocket_options:
            self._websocket_options["middleware"] = tuple(
                self._websocket_options["middleware"]
            )
        socket_url = (
            base_url.rstrip("/")
            .replace("https://", "wss://", 1)
            .replace("http://", "ws://", 1)
        )
        if self._websocket_options.get("base_url") is None:
            self._websocket_options["base_url"] = socket_url
        if self._adapter is not None:
            self._adapter["variables"] = {
                "baseUrl": socket_url,
                **(self._adapter.get("variables") or {}),
            }
            self.websocket = WebSocketClient.with_transports(**self._adapter)
        else:
            connection = self._connect(self._websocket_options, lazy=True)
            self.websocket = connection.lazy_client()

    def socket_url(
        self,
        name: str,
        values: Mapping[str, object],
        query: Mapping[str, object] | None = None,
    ) -> str:
        return resolve_socket_endpoint(
            SOCKETS[SocketName(name)],
            (self._adapter.get("variables") or {})
            if self._adapter is not None
            else socket_variables(self._websocket_options),
            values,
            query,
        ).url

    async def aclose(self) -> None:
        if self._close_task is None:
            self.auth.closed = True
            self._close_task = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._close_task)

    def _connect(
        self,
        options: WebSocketOptions,
        *,
        lazy: bool,
        open_connections: tuple[ConnectionName, ...] | None = None,
        path_variables: Mapping[str, object] | None = None,
    ) -> ClientConnection[WebSocketClient, ConnectionName]:
        return WebSocketClient.connect(
            lazy=lazy,
            auth=self.auth,
            open_connections=open_connections,
            path_variables=path_variables,
            **options,
        )

    async def _shutdown(self) -> None:
        try:
            await self.auth.aclose()
        finally:
            await self.websocket.aclose()
