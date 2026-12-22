from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from dishka import AsyncContainer, Scope
from fastapi import WebSocket

from fastapi_canon.errors import ContainerUnavailableError
from fastapi_canon.routing import (
    IdentityScope,
    VerifiedIdentities,
    bind_identities,
    identity_scope,
)
from fastapi_canon.websockets.dependencies import RpcResolver
from fastapi_canon.websockets.drain import RpcDrain
from fastapi_canon.websockets.options import ServeOptions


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


async def application_options(
    websocket: WebSocket, values: Mapping[type[Any], object]
) -> ServeOptions:
    container = getattr(websocket.app.state, "dishka_container", None)
    if container is None:
        raise ContainerUnavailableError(
            f"The WebSocket at {websocket.url.path!r} needs a Composition. "
            "Declare its router or socket in a Feature and call "
            "Composition(features=[...]).build(app)."
        )
    identities = identity_scope(websocket)
    drain = await container.get(RpcDrain)
    return ServeOptions(
        resolver=DishkaResolver(container),
        context={**values, **identities.values(), IdentityScope: identities},
        drain=drain,
    )
