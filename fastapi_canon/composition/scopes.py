from __future__ import annotations

from collections.abc import AsyncGenerator, Collection, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Provider, Scope
from fastapi import APIRouter, Depends, FastAPI, Request, WebSocket
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Scope as ASGIScope, Send

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations.base import (
    SessionLock,
    bind_service_session,
    request_parent,
)
from fastapi_canon.integrations.dishka import (
    declared_aliases,
    declared_factories,
    dependency_binding,
)
from fastapi_canon.routing import (
    GateValues,
    ScopeFactory,
    SessionGateValues,
    gate_scope,
    request_context,
)


def gate_value_provider(
    supplied: frozenset[type], *, session: frozenset[type]
) -> Provider:
    provider = Provider(scope=Scope.REQUEST)
    provider.from_context(GateValues)
    provider.from_context(SessionGateValues, scope=Scope.SESSION)
    for value_type in supplied - session:
        provider.provide(_RequestValue(value_type), provides=value_type)
    for value_type in session:
        provider.provide(
            _SessionValue(value_type), provides=value_type, scope=Scope.SESSION
        )
    return provider


@asynccontextmanager
async def request_scope(
    container: AsyncContainer, values: Iterable[object]
) -> AsyncGenerator[tuple[AsyncContainer, GateValues]]:
    supplied = GateValues()
    for value in values:
        supplied.bind(_supplied_type(container, value), request_scope, value)
    async with container(
        context={GateValues: supplied, SessionGateValues: supplied},
        scope=Scope.REQUEST,
    ) as scoped:
        yield scoped, supplied


class Scoped[ServiceT](ScopeFactory):
    def __init__(
        self,
        container: AsyncContainer,
        service: type[ServiceT],
        *,
        component: str = "",
    ) -> None:
        if container.scope is not Scope.APP:
            raise ConfigurationError("Scoped requires the application APP container")
        self._container = container
        self._service = service
        self._component = component

    @asynccontextmanager
    async def open(self) -> AsyncGenerator[ServiceT]:
        values = self._gate_values
        context = (
            None if values is None else {GateValues: values, SessionGateValues: values}
        )
        parent = request_parent(self._container)
        async with parent(context=context, scope=Scope.REQUEST) as scoped:
            yield await scoped.get(self._service, component=self._component)


@dataclass(frozen=True, slots=True)
class _ScopedFactory:
    target: DependencyKey

    def __call__(self, container: AsyncContainer) -> Scoped[object]:
        return Scoped(
            container, self.target.type_hint, component=self.target.component or ""
        )


def scoped_providers(
    providers: tuple[Provider, ...], registered: Collection[DependencyKey]
) -> tuple[Provider, ...]:
    components: dict[str, Provider] = {}
    for key, factory in scoped_factories(providers).items():
        if key in registered:
            continue
        component = key.component or ""
        if component not in components:
            components[component] = Provider(scope=Scope.APP, component=component)
        components[component].provide(factory, provides=key.type_hint)
    return tuple(components.values())


def scoped_factories(
    providers: tuple[Provider, ...],
) -> dict[DependencyKey, _ScopedFactory]:
    available: set[DependencyKey] = set()
    aliases: dict[DependencyKey, DependencyKey] = {}
    for provider in providers:
        available.update(
            factory.key
            for factory in declared_factories(provider)
            if factory.scope in (Scope.APP, Scope.SESSION, Scope.REQUEST)
        )
        aliases.update(declared_aliases(provider))
    factories = {}
    for target in available | aliases.keys():
        service = target.type_hint
        if not isinstance(service, type):
            continue
        source = target
        seen: set[DependencyKey] = set()
        while source in aliases and source not in seen:
            seen.add(source)
            source = aliases[source]
        if source not in available:
            continue
        key = target.replace(Scoped[service])  # type: ignore[valid-type]  # The registered service class forms a Dishka key at runtime.
        factories[key] = _ScopedFactory(target)
    return factories


def background_dependency_available(
    container: AsyncContainer | None, key: DependencyKey, through_scope: Scope
) -> bool:
    pending = [(key, through_scope)]
    seen: set[tuple[DependencyKey, Scope]] = set()
    while pending:
        current, scope = pending.pop()
        if (current, scope) in seen:
            continue
        seen.add((current, scope))
        binding = dependency_binding(container, current, scope)
        if binding is None:
            return False
        if isinstance(binding.source, _ScopedFactory):
            pending.append((binding.source.target, Scope.REQUEST))
            continue
        if binding.scope is Scope.APP or current.type_hint is AsyncContainer:
            continue
        if binding.from_context:
            return False
        pending.extend((dependency, scope) for dependency in binding.dependencies)
    return True


def reachable_keys(
    container: AsyncContainer, roots: Iterable[DependencyKey]
) -> frozenset[DependencyKey]:
    pending = list(roots)
    seen: set[DependencyKey] = set()
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        binding = dependency_binding(container, key, Scope.STEP)
        if binding is None:
            continue
        if isinstance(binding.source, _ScopedFactory):
            pending.append(binding.source.target)
        pending.extend(binding.requirements)
    return frozenset(seen)


def install_scopes(app: FastAPI, container: AsyncContainer) -> None:
    app.state.dishka_container = container
    app.state.canon_gate_branch = _gate_branch
    app.add_middleware(_SocketScopeMiddleware)
    dependency = Depends(http_request_scope, scope="function")
    existing = APIRouter()
    existing.routes.extend(app.router.routes)
    dependencies = app.router.dependencies
    app.router.dependencies = [dependency]
    app.router.routes.clear()
    app.include_router(existing)
    app.router.dependencies = [dependency, *dependencies]


@asynccontextmanager
async def _gate_branch(
    connection: HTTPConnection, values: GateValues
) -> AsyncGenerator[AsyncContainer]:
    parent = request_parent(connection.app.state.dishka_container)
    context = {
        GateValues: values,
        SessionGateValues: values,
        HTTPConnection: connection,
        type(connection): connection,
    }
    async with parent(context=context, scope=Scope.REQUEST) as scoped:
        yield scoped


async def http_request_scope(
    connection: HTTPConnection,
) -> AsyncGenerator[None]:
    if not isinstance(connection, Request):
        yield
        return
    async with connection.app.state.dishka_container(
        request_context(connection), scope=Scope.REQUEST
    ) as container:
        connection.state.dishka_container = container
        try:
            yield
        finally:
            connection.state.dishka_container = connection.app.state.dishka_container


class _SocketScopeMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: ASGIScope, receive: Receive, send: Send) -> None:
        if scope["type"] != "websocket":
            await self._app(scope, receive, send)
            return
        socket = WebSocket(scope, receive, send)
        container: AsyncContainer = socket.app.state.dishka_container
        async with container(
            {WebSocket: socket, SessionGateValues: gate_scope(socket)},
            lock_factory=SessionLock,
            scope=Scope.SESSION,
        ) as session:
            socket.state.dishka_container = session
            with bind_service_session(container, session):
                await self._app(scope, receive, send)


def _supplied_type(container: AsyncContainer, value: object) -> type:
    for candidate in type(value).__mro__:
        key = DependencyKey(candidate, DEFAULT_COMPONENT)
        binding = dependency_binding(container, key, Scope.REQUEST)
        if binding is not None and isinstance(
            binding.source, (_RequestValue, _SessionValue)
        ):
            return candidate
    raise ConfigurationError(
        f"No gate of this application supplies {type(value).__name__}"
    )


@dataclass(frozen=True, slots=True)
class _RequestValue:
    value_type: type

    def __call__(self, values: GateValues) -> object:
        return values.get(self.value_type)


@dataclass(frozen=True, slots=True)
class _SessionValue:
    value_type: type

    def __call__(self, values: SessionGateValues) -> object:
        return values.get(self.value_type)
