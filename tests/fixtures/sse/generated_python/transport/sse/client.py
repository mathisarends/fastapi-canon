from __future__ import annotations

from collections.abc import Mapping
from types import TracebackType

import httpx

from ._root.api import Api as _Root
from .namespaces.runs.api import RunsApi
from .runtime import OpenStream, Transport


class Client(_Root):
    def __init__(
        self,
        base_url: str,
        *,
        headers: Mapping[str, str] | None = None,
        http_client: httpx.AsyncClient | None = None,
        open_stream: OpenStream | None = None,
    ) -> None:
        self._transport = Transport(
            base_url,
            headers=headers,
            http_client=http_client,
            open_stream=open_stream,
        )
        super().__init__(self._transport)
        self.runs = RunsApi(self._transport)

    async def aclose(self) -> None:
        await self._transport.aclose()

    async def __aenter__(self) -> Client:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()
