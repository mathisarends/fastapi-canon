from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from inspect import getattr_static, iscoroutinefunction

from dishka import AsyncContainer, DependencyKey, Scope
from dishka.integrations.starlette import ContainerMiddleware
from fastapi import APIRouter, Depends, FastAPI, Request
from starlette.requests import HTTPConnection
from starlette.types import Receive, Send
from starlette.types import Scope as ASGIScope


class ServiceScope[ServiceT]:
    def __init__(
        self,
        container: AsyncContainer,
        service: type[ServiceT],
        *,
        component: str = "",
    ) -> None:
        self._container = container
        self._service = service
        self._component = component

    @asynccontextmanager
    async def __call__(self) -> AsyncGenerator[ServiceT]:
        async with self._container(scope=Scope.REQUEST) as scoped:
            yield await scoped.get(self._service, component=self._component)


class Scoped[UseCaseT]:
    def __init__(
        self,
        container: AsyncContainer,
        use_case: type[UseCaseT],
        *,
        component: str = "",
    ) -> None:
        if container.scope is not Scope.APP:
            raise ValueError("Scoped requires the application APP container")
        if not iscoroutinefunction(getattr_static(use_case, "__call__", None)):
            raise TypeError("Scoped requires a use case with async __call__")
        self._scope = ServiceScope(container, use_case, component=component)

    async def __call__[**Parameters, ResultT](
        self: Scoped[Callable[Parameters, Awaitable[ResultT]]],
        *args: Parameters.args,
        **kwargs: Parameters.kwargs,
    ) -> ResultT:
        async with self._scope() as use_case:
            return await use_case(*args, **kwargs)


class _SocketScopeMiddleware(ContainerMiddleware):
    async def __call__(self, scope: ASGIScope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            await self.app(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)


def dependency_available(
    container: AsyncContainer | None, key: DependencyKey, through_scope: Scope
) -> bool:
    if container is None:
        return False
    parent: AsyncContainer | None = container
    while parent is not None:
        if parent.registry.get_factory(key) is not None:
            return True
        parent = parent.parent_container
    if container.scope is through_scope:
        return False
    registry = container.registry.child_registry
    while registry is not None:
        if registry.get_factory(key) is not None:
            return True
        if registry.scope is through_scope:
            break
        registry = registry.child_registry
    return False


def install_scopes(app: FastAPI, container: AsyncContainer) -> None:
    app.state.dishka_container = container
    app.add_middleware(_SocketScopeMiddleware)
    dependency = Depends(_http_request_scope, scope="function")
    existing = APIRouter()
    existing.routes.extend(app.router.routes)
    dependencies = app.router.dependencies
    app.router.dependencies = [dependency]
    app.router.routes.clear()
    app.include_router(existing)
    app.router.dependencies = [dependency, *dependencies]


async def _http_request_scope(
    connection: HTTPConnection,
) -> AsyncGenerator[None]:
    if not isinstance(connection, Request):
        yield
        return
    async with connection.app.state.dishka_container(
        {Request: connection, HTTPConnection: connection}, scope=Scope.REQUEST
    ) as container:
        connection.state.dishka_container = container
        try:
            yield
        finally:
            connection.state.dishka_container = connection.app.state.dishka_container
