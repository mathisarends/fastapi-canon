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
    option_dependencies,
    positive_ttl,
    resolved_option,
)

logger = logging.getLogger(__name__)

_RENEWALS_PER_TTL = 3
_USABLE_TTL = 5 / 6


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

    @property
    def dependencies(self) -> tuple[Any, ...]:
        return tuple(option_dependencies(self._renew, self._ttl_seconds))

    def validate(self, container: AsyncContainer | None) -> None:
        self._renew.validate(container, Scope.REQUEST)
        if isinstance(self._ttl_seconds, Invocation | Setting):
            self._ttl_seconds.validate(container, Scope.APP)

    async def resolve(self, container: AsyncContainer | None) -> ClaimLease | None:
        ttl_seconds = await resolved_option(self._ttl_seconds, container, positive_ttl)
        if ttl_seconds is None:
            return None
        return ClaimLease(self._owner, self._renew, ttl_seconds)


class _LostClaim(asyncio.CancelledError):
    pass


@dataclass(frozen=True, slots=True)
class ClaimLease:
    owner: str
    renew: Invocation
    ttl_seconds: float

    @asynccontextmanager
    async def hold(
        self,
        container: AsyncContainer | None,
        item: object,
        deadline: asyncio.Timeout,
        *,
        claimed_at: float,
    ) -> AsyncGenerator[None]:
        now = asyncio.get_running_loop().time()
        if claimed_at + self._usable_seconds <= now:
            async with asyncio.timeout(self._interval):
                held = await self._renewed(container, item)
            if (
                not held
                or asyncio.get_running_loop().time() >= now + self._usable_seconds
            ):
                raise _LostClaim
            claimed_at = now
        deadline.reschedule(claimed_at + self._usable_seconds)
        renewing = asyncio.create_task(
            self._keep(container, item, deadline, due=claimed_at + self._interval),
            name=f"{self.owner} lease",
        )
        try:
            yield
        except Exception:
            if not deadline.expired():
                raise
            logger.warning(
                "Consumer %s failed after it lost its lease", self.owner, exc_info=True
            )
        finally:
            expires = deadline.when()
            if not deadline.expired():
                deadline.reschedule(None)
            elif not renewing.done():
                logger.warning(
                    "Consumer %s was cancelled before its lease of %s seconds expired",
                    self.owner,
                    self.ttl_seconds,
                )
            renewing.cancel()
            await asyncio.wait([renewing])
        if deadline.expired():
            raise asyncio.CancelledError
        if expires is not None and expires <= asyncio.get_running_loop().time():
            raise _LostClaim

    @property
    def _interval(self) -> float:
        return self.ttl_seconds / _RENEWALS_PER_TTL

    @property
    def _usable_seconds(self) -> float:
        return self.ttl_seconds * _USABLE_TTL

    async def _keep(
        self,
        container: AsyncContainer | None,
        item: object,
        deadline: asyncio.Timeout,
        *,
        due: float,
    ) -> None:
        loop = asyncio.get_running_loop()
        held = True
        while held:
            await asyncio.sleep(due - loop.time())
            started = loop.time()
            due = started + self._interval
            try:
                async with asyncio.timeout_at(due):
                    held = await self._renewed(container, item)
            except Exception:
                logger.warning(
                    "Consumer %s could not renew its lease", self.owner, exc_info=True
                )
                continue
            if not deadline.expired():
                deadline.reschedule(started + self._usable_seconds if held else started)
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
    except _LostClaim:
        run.finish("cancelled")
    except TimeoutError:
        if not deadline.expired():
            raise
        run.finish("cancelled")
