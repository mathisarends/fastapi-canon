from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import KW_ONLY, dataclass
from typing import Any, Concatenate

from dishka import AsyncContainer, Scope

from fastapi_canon.logging.jobs import JobRun

from .invocation import (
    Invocation,
    Option,
    Setting,
    bind_option,
    declared_option,
    positive_ttl,
    resolved_option,
)

logger = logging.getLogger(__name__)

_RENEWALS_PER_TTL = 3


@dataclass(frozen=True, slots=True)
class Lease[T]:
    renew: Callable[Concatenate[T, ...], Awaitable[bool]]
    _: KW_ONLY
    ttl_seconds: Option[float]


class DeclaredLease:
    def __init__(self, lease: Lease[Any], *, owner: str) -> None:
        raw_lease: object = lease
        if not isinstance(raw_lease, Lease):
            raise TypeError(f"{owner} lease must be a Lease")
        self._owner = owner
        self._renew = Invocation(lease.renew, positional=True, role="lease")
        ttl_seconds = declared_option(lease.ttl_seconds, positive_ttl)
        self._ttl_seconds = bind_option(ttl_seconds, f"{owner} ttl_seconds")

    def validate(self, container: AsyncContainer | None) -> None:
        self._renew.validate(container, Scope.REQUEST)
        if isinstance(self._ttl_seconds, Invocation | Setting):
            self._ttl_seconds.validate(container, Scope.APP)

    async def resolve(self, container: AsyncContainer | None) -> ClaimLease | None:
        ttl_seconds = await resolved_option(self._ttl_seconds, container, positive_ttl)
        if ttl_seconds is None:
            return None
        return ClaimLease(self._owner, self._renew, ttl_seconds)


@dataclass(frozen=True, slots=True)
class ClaimLease:
    owner: str
    renew: Invocation
    ttl_seconds: float

    @asynccontextmanager
    async def hold(
        self, container: AsyncContainer | None, item: object, deadline: asyncio.Timeout
    ) -> AsyncGenerator[None]:
        deadline.reschedule(asyncio.get_running_loop().time() + self.ttl_seconds)
        renewing = asyncio.create_task(
            self._keep(container, item, deadline), name=f"{self.owner} lease"
        )
        try:
            yield
        finally:
            if not deadline.expired():
                deadline.reschedule(None)
            elif not renewing.done():
                logger.warning(
                    "Consumer %s was cancelled: its lease expired after %s seconds",
                    self.owner,
                    self.ttl_seconds,
                )
            renewing.cancel()
            await asyncio.wait([renewing])
        if deadline.expired():
            raise asyncio.CancelledError

    async def _keep(
        self, container: AsyncContainer | None, item: object, deadline: asyncio.Timeout
    ) -> None:
        loop = asyncio.get_running_loop()
        held = True
        while held:
            await asyncio.sleep(self.ttl_seconds / _RENEWALS_PER_TTL)
            started = loop.time()
            try:
                held = await self._renewed(container, item)
            except Exception:
                logger.warning(
                    "Consumer %s could not renew its lease", self.owner, exc_info=True
                )
                continue
            if not deadline.expired():
                deadline.reschedule(started + self.ttl_seconds if held else started)
        logger.info(
            "Consumer %s was cancelled: %s returned False", self.owner, self.renew.name
        )

    async def _renewed(self, container: AsyncContainer | None, item: object) -> bool:
        if container is None:
            held = await self.renew.invoke(None, item)
        else:
            async with container(scope=Scope.REQUEST) as scoped:
                held = await self.renew.invoke(scoped, item)
        if not isinstance(held, bool):
            raise TypeError(f"Background lease {self.renew.name} must return a bool")
        return held


@asynccontextmanager
async def claim_deadline(run: JobRun) -> AsyncGenerator[asyncio.Timeout]:
    deadline = asyncio.timeout(None)
    try:
        async with deadline:
            yield deadline
    except TimeoutError:
        if not deadline.expired():
            raise
        run.finish("cancelled")
