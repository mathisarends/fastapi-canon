from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from dishka import AsyncContainer, Scope
from fastapi import WebSocket

from fastapi_canon.routing import (
    IdentityScope,
    VerifiedIdentities,
    bind_identities,
)
from fastapi_canon.websockets.dependencies import EmptyResolver, RpcResolver


class DishkaResolver:
    def __init__(
        self, container: AsyncContainer, identities: IdentityScope | None = None
    ) -> None:
        self._container = container
        self._identities = identities

    async def resolve[DependencyT](self, dependency: type[DependencyT]) -> DependencyT:
        value = await self._container.get(dependency)
        return bind_identities(value, self._identities)

    @asynccontextmanager
    async def enter_connection(
        self,
        context: Mapping[type[Any], object],
    ) -> AsyncGenerator[RpcResolver, None]:
        async with self._container(
            context=dict(context),
            scope=Scope.SESSION,
        ) as session_container:
            identities = context.get(IdentityScope)
            yield DishkaResolver(
                session_container,
                identities if isinstance(identities, IdentityScope) else None,
            )

    @asynccontextmanager
    async def enter_scope(self) -> AsyncGenerator[RpcResolver, None]:
        child = (
            self._container(context={VerifiedIdentities: self._identities})
            if self._identities is not None
            else self._container()
        )
        async with child as request_container:
            yield DishkaResolver(request_container, self._identities)


def connection_resolver(websocket: WebSocket) -> RpcResolver:
    container = getattr(websocket.app.state, "dishka_container", None)
    return EmptyResolver() if container is None else DishkaResolver(container)
