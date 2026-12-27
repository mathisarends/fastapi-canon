from __future__ import annotations

import asyncio
from collections.abc import Mapping
from functools import partial

import httpx

from .transport.auth import ClientAuth
from .transport.http import Http
from .transport.options import Timeout
from .transport.sse import Client as StreamClient


class Context:
    def __init__(
        self,
        base_url: str,
        auth: ClientAuth | None,
        *,
        headers: Mapping[str, str] | None,
        http_client: httpx.AsyncClient | None,
        timeout_seconds: Timeout,
        retry_attempts: int = 0,
    ) -> None:
        self._close_task: asyncio.Task[None] | None = None
        self.http = Http(
            base_url, headers, http_client, auth, timeout_seconds, retry_attempts
        )
        self.auth = self.http.auth
        self.sse = StreamClient(
            base_url,
            headers=headers,
            http_client=self.http.client,
            open_stream=partial(self.http.open_stream, transport="sse"),
        )

    async def aclose(self) -> None:
        if self._close_task is None:
            self.auth.closed = True
            self._close_task = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._close_task)

    async def _shutdown(self) -> None:
        await self.http.aclose()
