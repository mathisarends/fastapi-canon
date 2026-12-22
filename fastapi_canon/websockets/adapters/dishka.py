from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from inspect import Parameter, signature
from typing import TYPE_CHECKING, Any, cast, get_type_hints

if TYPE_CHECKING:
    from dishka import AsyncContainer
    from fastapi import WebSocket


from fastapi_canon.errors import ConfigurationError, MissingDependencyError
from fastapi_canon.routing import (
    IdentityScope,
    VerifiedIdentities,
    bind_identities,
    identity_scope,
)
from fastapi_canon.websockets.dependencies import RpcResolver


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
        try:
            from dishka import Scope
        except ImportError as error:
            raise MissingDependencyError(
                "The Dishka integration requires a complete fastapi-canon installation",
                name="dishka",
            ) from error
        container_scope = getattr(self._container, "scope", None)
        if container_scope is not None and container_scope is not Scope.APP:
            raise ConfigurationError(
                "DishkaResolver needs the APP container "
                "(app.state.dishka_container), got a "
                f"{container_scope.name} container. Canon opens the SESSION "
                "scope per connection itself."
            )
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


class Dishka:
    def for_websocket(self, websocket: WebSocket) -> DishkaResolver:
        return DishkaResolver(websocket.app.state.dishka_container)

    @asynccontextmanager
    async def preparation_scope(
        self, websocket: WebSocket
    ) -> AsyncGenerator[RpcResolver]:
        from dishka import Scope
        from fastapi import WebSocket
        from starlette.requests import HTTPConnection

        previous = getattr(websocket.state, "dishka_container", None)
        parent = previous or websocket.app.state.dishka_container
        identities = identity_scope(websocket)
        async with parent(
            {
                WebSocket: websocket,
                HTTPConnection: websocket,
                VerifiedIdentities: identities,
            },
            scope=Scope.REQUEST,
        ) as request_container:
            websocket.state.dishka_container = request_container
            try:
                yield DishkaResolver(request_container, identities)
            finally:
                if previous is None:
                    del websocket.state.dishka_container
                else:
                    websocket.state.dishka_container = previous

    def dependency[FunctionT: Callable[..., Any]](
        self, function: FunctionT
    ) -> FunctionT:
        try:
            from dishka.integrations.base import wrap_injection
            from fastapi import WebSocket
        except ImportError as error:
            raise MissingDependencyError(
                "Reinstall fastapi-canon with its required Dishka dependency",
                name="dishka",
            ) from error
        hints = get_type_hints(function)
        parameters = signature(function).parameters
        websocket_name = next(
            (name for name in parameters if hints.get(name) is WebSocket), None
        )
        additional_params = []
        if websocket_name is None:
            websocket_name = "_canon_websockets_websocket"
            while websocket_name in parameters:
                websocket_name = "_" + websocket_name
            additional_params.append(
                Parameter(
                    websocket_name,
                    Parameter.KEYWORD_ONLY,
                    annotation=WebSocket,
                )
            )
        return cast(
            FunctionT,
            wrap_injection(
                func=function,
                is_async=True,
                additional_params=additional_params,
                container_getter=lambda _, values: (
                    values[websocket_name].state.dishka_container
                ),
            ),
        )
