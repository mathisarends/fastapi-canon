from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from dishka import AsyncContainer, Scope
from fastapi import WebSocket

from fastapi_canon.errors import ContainerUnavailableError
from fastapi_canon.integrations.base import SessionLock, bind_service_session
from fastapi_canon.routing import (
    GateScope,
    GateValues,
    SessionGateValues,
    bind_gate_values,
    gate_scope,
)
from fastapi_canon.websockets.dependencies import DependencyResolver
from fastapi_canon.websockets.drain import Drain
from fastapi_canon.websockets.options import ServeOptions


class DishkaResolver:
    def __init__(
        self, container: AsyncContainer, gate_values: GateValues | None = None
    ) -> None:
        self._container = container
        self._gate_values = gate_values

    async def resolve[DependencyT](self, dependency: type[DependencyT]) -> DependencyT:
        value = await self._container.get(dependency)
        return bind_gate_values(value, self._gate_values)

    @asynccontextmanager
    async def enter_connection(
        self,
        context: Mapping[type[Any], object],
    ) -> AsyncGenerator[DependencyResolver, None]:
        gates = context.get(GateScope)
        gate_values = gates if isinstance(gates, GateScope) else None
        supplied = {} if gate_values is None else {SessionGateValues: gate_values}
        async with self._container(
            context={**context, **supplied},
            lock_factory=SessionLock,
            scope=Scope.SESSION,
        ) as session_container:
            with bind_service_session(self._container, session_container):
                yield DishkaResolver(session_container, gate_values)

    @asynccontextmanager
    async def enter_scope(self) -> AsyncGenerator[DependencyResolver, None]:
        if self._gate_values is None:
            async with self._container() as request_container:
                yield DishkaResolver(request_container)
            return
        values = GateValues(self._gate_values)
        async with self._container(context={GateValues: values}) as request_container:
            yield DishkaResolver(request_container, values)

    def supply(self, values: GateValues) -> None:
        if self._gate_values is not None:
            self._gate_values.update(values)


async def application_options(websocket: WebSocket) -> ServeOptions:
    container = getattr(websocket.app.state, "dishka_container", None)
    if container is None:
        raise ContainerUnavailableError(
            f"The WebSocket at {websocket.url.path!r} needs an Application. "
            "Declare its router or socket in a Feature and call "
            "Application(features=[...]).build(app)."
        )
    gates = gate_scope(websocket)
    drain = await container.get(Drain)
    return ServeOptions(
        resolver=DishkaResolver(container),
        context={**gates.values(), GateScope: gates},
        drain=drain,
    )
