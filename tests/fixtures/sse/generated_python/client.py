from __future__ import annotations

from collections.abc import Mapping
from typing import Self

import httpx

from .context import Context
from .operations import Operations
from .runs import RunsClient
from .transport import ClientAuth
from .transport.options import DEFAULT, Timeout


class Client(Operations):
    def __init__(
        self,
        base_url: str,
        *,
        auth: ClientAuth | None = None,
        headers: Mapping[str, str] | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: Timeout = DEFAULT,
    ) -> None:
        self._ctx = Context(
            base_url,
            auth,
            headers=headers,
            http_client=http_client,
            timeout_seconds=timeout_seconds,
        )
        super().__init__(self._ctx)
        self.runs = RunsClient(self._ctx)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._ctx.aclose()
