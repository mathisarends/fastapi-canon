from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from inspect import isasyncgenfunction
from typing import Any

from dishka import AsyncContainer, Scope

from fastapi_canon.errors import FeatureConfigurationError

from .invocation import bound_dependencies, call_kind, require_dependency
from .shutdown import BackgroundShutdown

logger = logging.getLogger(__name__)

_RETRY_SECONDS = 1

type Lost = Callable[[], Awaitable[None]]
type DeclaredLeadership = Callable[..., AbstractAsyncContextManager[Lost]]
type Election = Callable[[BackgroundShutdown], Coroutine[Any, Any, None]]


class Leadership:
    def __init__(self, declared: DeclaredLeadership) -> None:
        raw_declared: object = declared
        if not callable(raw_declared) or call_kind(declared) == "async":
            raise FeatureConfigurationError(
                "Background leadership must be an async context manager"
            )
        self._declared = declared
        self.name = getattr(declared, "__qualname__", type(declared).__qualname__)
        self._label = f"Leadership {self.name}"
        self._dependencies = bound_dependencies(
            declared, label=self._label, positional=False
        )
        self._context = _context_manager(declared)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Leadership) and self._declared == other._declared

    def __hash__(self) -> int:
        return hash(self.name)

    @property
    def dependencies(self) -> tuple[Any, ...]:
        return tuple(dependency for _, dependency in self._dependencies)

    def validate(self, container: AsyncContainer | None) -> None:
        for _, dependency in self._dependencies:
            require_dependency(container, dependency, Scope.APP, label=self._label)

    async def lead(
        self,
        container: AsyncContainer | None,
        running: Callable[[], AbstractAsyncContextManager[object]],
        shutdown: BackgroundShutdown,
    ) -> None:
        with shutdown.task():
            while True:
                try:
                    async with self._hold(container) as lost:
                        logger.info("Leadership %s acquired", self.name)
                        async with running():
                            await lost()
                    logger.warning("Leadership %s lost", self.name)
                except Exception:
                    logger.exception("Leadership %s failed", self.name)
                await asyncio.sleep(_RETRY_SECONDS)

    @asynccontextmanager
    async def _hold(self, container: AsyncContainer | None) -> AsyncGenerator[Lost]:
        services = {}
        if container is not None:
            services = {
                name: await container.get(dependency)
                for name, dependency in self._dependencies
            }
        async with self._context(**services) as lost:
            if not callable(lost):
                raise TypeError(
                    f"{self._label} must yield an async callable that returns when "
                    "leadership is lost"
                )
            yield lost


def _context_manager(declared: DeclaredLeadership) -> Callable[..., Any]:
    if isasyncgenfunction(declared):
        return asynccontextmanager(declared)
    return declared
