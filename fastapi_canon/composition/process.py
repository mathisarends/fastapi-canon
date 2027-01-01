from collections.abc import AsyncGenerator, Callable, Iterable, Mapping
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    AsyncExitStack,
    ExitStack,
    asynccontextmanager,
    nullcontext,
)
from dataclasses import dataclass
from typing import Any

from dishka import AsyncContainer, DependencyKey

from .environment import resolve_settings

# smelt: open-mapping -- Starlette lifespan state
type LifespanState = Mapping[str, Any]
type Stage = Callable[[], AbstractAsyncContextManager[LifespanState | None]]


class IntegrationFinalizers:
    def __init__(self, stack: ExitStack) -> None:
        self._stack = stack

    def __call__(self) -> None:
        self._stack.close()

    async def close(self, container: AsyncContainer | None) -> None:
        try:
            if container is not None:
                await container.close()
        finally:
            self()


@dataclass(frozen=True, slots=True)
class Process:
    container: AsyncContainer | None
    finalizers: IntegrationFinalizers
    settings: tuple[DependencyKey, ...]
    logging: Callable[[], AbstractContextManager[None]] = nullcontext

    @asynccontextmanager
    async def open(self, stages: Iterable[Stage] = ()) -> AsyncGenerator[LifespanState]:
        async with AsyncExitStack() as stack:
            try:
                stack.enter_context(self.logging())
            finally:
                stack.push_async_callback(self.finalizers.close, self.container)
            if self.container is not None:
                await resolve_settings(self.container, self.settings)
            merged: dict[str, object] = {}
            for stage in stages:
                state = await stack.enter_async_context(stage())
                if state is not None:
                    merged.update(state)
            yield merged
