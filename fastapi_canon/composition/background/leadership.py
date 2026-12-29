from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from inspect import isasyncgenfunction
from typing import Any

from dishka import AsyncContainer, Scope

from fastapi_canon.errors import FeatureConfigurationError

from .invocation import bound_dependencies, require_dependency

type Lost = Callable[[], Awaitable[None]]
type DeclaredLeadership = Callable[..., AbstractAsyncContextManager[Lost]]


class Leadership:
    def __init__(self, declared: DeclaredLeadership, *, worker: str) -> None:
        raw_declared: object = declared
        if not callable(raw_declared):
            raise FeatureConfigurationError(
                f"worker {worker!r} leadership must be an async context manager"
            )
        self.name = getattr(declared, "__qualname__", type(declared).__qualname__)
        self._label = f"Leadership {self.name}"
        self._dependencies = bound_dependencies(
            declared, label=self._label, positional=False
        )
        self._declared = _context_manager(declared)

    def validate(self, container: AsyncContainer | None) -> None:
        for _, dependency in self._dependencies:
            require_dependency(container, dependency, Scope.APP, label=self._label)

    @asynccontextmanager
    async def hold(self, container: AsyncContainer | None) -> AsyncGenerator[Lost]:
        services = {}
        if container is not None:
            services = {
                name: await container.get(dependency)
                for name, dependency in self._dependencies
            }
        async with self._declared(**services) as lost:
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
