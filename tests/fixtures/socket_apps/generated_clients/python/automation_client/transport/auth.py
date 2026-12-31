from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from .problem import ApiError, TransportError


@dataclass(frozen=True, slots=True)
class AuthContext:
    transport: Literal["http", "sse", "websocket"]
    url: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ClientAuth:
    get_credentials: Callable[[AuthContext], Awaitable[Mapping[str, str]]] | None = None
    on_credentials_expired: Callable[[AuthContext], Awaitable[bool | None]] | None = (
        None
    )


class AuthSession:
    def __init__(self, auth: ClientAuth | None) -> None:
        self.provider = auth or ClientAuth()
        self.version = 0
        self._refreshing: asyncio.Task[bool] | None = None
        self._owner: ContextVar[asyncio.Task[object] | None] = ContextVar(
            "refresh_owner", default=None
        )
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True
        if pending := self._refreshing:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    async def credentials(
        self, context: AuthContext
    ) -> tuple[Mapping[str, str], int, ApiError | None]:
        """Return headers, their version and any shared renewal denial."""
        provider = self.provider.get_credentials
        while True:
            denial = await self._settle()
            if self.closed:
                raise RuntimeError("The client is closed")
            if denial is not None and context.transport == "websocket":
                raise denial
            version = self.version
            headers: Mapping[str, str] = await provider(context) if provider else {}
            if self.closed:
                raise RuntimeError("The client is closed")
            # A refresh that started or finished meanwhile replaces what was just read.
            if version == self.version and not self._blocking():
                return headers, version, denial

    def _blocking(self) -> asyncio.Task[bool] | None:
        pending = self._refreshing
        return None if self._owner.get() is pending else pending

    async def _settle(self) -> ApiError | None:
        denial: ApiError | None = None
        while pending := self._blocking():
            denial = None
            try:
                await self._wait_for_refresh(pending)
            except ApiError as error:
                if error.renewal != "rejected":
                    raise
                denial = error
        return denial

    async def renew(self, context: AuthContext, version: int) -> bool | None:
        callback = self.provider.on_credentials_expired
        if callback is None or (
            self._refreshing and self._owner.get() is self._refreshing
        ):
            return None
        while version == self.version:
            if self.closed:
                raise RuntimeError("The client is closed")
            if self._refreshing is None:
                self._refreshing = asyncio.create_task(self._refresh(context, callback))
                self._refreshing.add_done_callback(self._finished)
                return await self._wait_for_refresh(self._refreshing)
            await self._wait_for_refresh(self._refreshing)
        return True

    async def _refresh(
        self,
        context: AuthContext,
        callback: Callable[[AuthContext], Awaitable[bool | None]],
    ) -> bool:
        token = self._owner.set(asyncio.current_task())
        try:
            if await callback(context) is False:
                return False
        except Exception as cause:
            status = (
                cause.status
                if isinstance(cause, ApiError)
                else getattr(getattr(cause, "response", None), "status_code", None)
            )
            if status == 401:
                denial = ApiError(
                    "Credential renewal rejected", status=401, code="http_401"
                )
                denial.renewal = "rejected"
                raise denial from cause
            failure = TransportError(
                "Credential renewal failed", code="credentials_renewal_failed"
            )
            failure.renewal = "failed"
            raise failure from cause
        finally:
            self._owner.reset(token)
        self.version += 1
        return True

    def _finished(self, pending: asyncio.Task[bool]) -> None:
        if self._refreshing is pending:
            self._refreshing = None
        if not pending.cancelled():
            pending.exception()

    async def _wait_for_refresh(self, pending: asyncio.Task[bool]) -> bool:
        try:
            renewed = await asyncio.shield(pending)
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if (
                self.closed
                and pending.cancelled()
                and caller
                and not caller.cancelling()
            ):
                raise RuntimeError("The client is closed") from None
            raise
        finally:
            # A waiter can resume before the done callback of the task runs.
            if pending.done() and self._refreshing is pending:
                self._refreshing = None
        if self.closed:
            raise RuntimeError("The client is closed")
        return renewed
