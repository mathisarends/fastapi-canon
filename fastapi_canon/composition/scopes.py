from __future__ import annotations

from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Collection,
    Iterable,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass
from inspect import getattr_static, iscoroutinefunction

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Provider, Scope
from dishka.entities.factory_type import FactoryType
from fastapi import APIRouter, Depends, FastAPI, Request, WebSocket
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Send
from starlette.types import Scope as ASGIScope

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integration import (
    SessionLock,
    bind_service_session,
    dependency_factory,
    request_parent,
)
from fastapi_canon.routing import (
    GateValues,
    ScopeFactory,
    SessionGateValues,
    bind_gate_values,
    gate_scope,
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


class ServiceScope[ServiceT](ScopeFactory):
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
        values = self._gate_values
        context = (
            None if values is None else {GateValues: values, SessionGateValues: values}
        )
        parent = request_parent(self._container)
        async with parent(context=context, scope=Scope.REQUEST) as scoped:
            yield await scoped.get(self._service, component=self._component)


class Scoped[UseCaseT](ScopeFactory):
    def __init__(
        self,
        container: AsyncContainer,
        use_case: type[UseCaseT],
        *,
        component: str = "",
    ) -> None:
        _validate_scoped(container, use_case)
        self._scope = ServiceScope(container, use_case, component=component)

    async def __call__[**Parameters, ResultT](
        self: Scoped[Callable[Parameters, Awaitable[ResultT]]],
        *args: Parameters.args,
        **kwargs: Parameters.kwargs,
    ) -> ResultT:
        scope = bind_gate_values(self._scope, self._gate_values)
        async with scope() as use_case:
            return await use_case(*args, **kwargs)


def _validate_scoped(container: AsyncContainer, use_case: type) -> None:
    if container.scope is not Scope.APP:
        raise ConfigurationError("Scoped requires the application APP container")
    if not _is_async_use_case(use_case):
        raise ConfigurationError("Scoped requires a use case with async __call__")


def _is_async_use_case(use_case: type) -> bool:
    return iscoroutinefunction(getattr_static(use_case, "__call__", None))


@dataclass(frozen=True, slots=True)
class _ScopedFactory:
    target: DependencyKey
    wrapper: type[Scoped[object]] | type[ServiceScope[object]]

    def __call__(
        self, container: AsyncContainer
    ) -> Scoped[object] | ServiceScope[object]:
        return self.wrapper(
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
        component = provider.component
        available.update(
            factory.provides.with_component(component)
            for factory in provider.factories
            if factory.scope in (Scope.APP, Scope.SESSION, Scope.REQUEST)
        )
        aliases.update(
            (
                alias.provides.with_component(component),
                alias.source.with_component(component),
            )
            for alias in provider.aliases
        )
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
        wrappers = (
            (ServiceScope, Scoped) if _is_async_use_case(service) else (ServiceScope,)
        )
        for wrapper in wrappers:
            key = target.replace(wrapper[service])
            factories[key] = _ScopedFactory(target, wrapper)
    return factories


def dependency_available(
    container: AsyncContainer | None, key: DependencyKey, through_scope: Scope
) -> bool:
    return dependency_factory(container, key, through_scope) is not None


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
        factory = dependency_factory(container, current, scope)
        if factory is None:
            return False
        if isinstance(factory.source, _ScopedFactory):
            pending.append((factory.source.target, Scope.REQUEST))
            continue
        if factory.scope is Scope.APP or current.type_hint is AsyncContainer:
            continue
        if factory.type is FactoryType.CONTEXT:
            return False
        pending.extend((dependency, scope) for dependency in factory.dependencies)
        pending.extend(
            (dependency, scope) for dependency in factory.kw_dependencies.values()
        )
    return True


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
        factory = dependency_factory(container, key, Scope.REQUEST)
        if factory is not None and isinstance(
            factory.source, (_RequestValue, _SessionValue)
        ):
            return candidate
    raise ConfigurationError(
        f"No gate of this application supplies {type(value).__name__}"
    )


async def _http_request_scope(
    connection: HTTPConnection,
) -> AsyncGenerator[None]:
    if not isinstance(connection, Request):
        yield
        return
    values = gate_scope(connection)
    async with connection.app.state.dishka_container(
        {
            Request: connection,
            HTTPConnection: connection,
            GateValues: values,
            SessionGateValues: values,
        },
        scope=Scope.REQUEST,
    ) as container:
        connection.state.dishka_container = container
        try:
            yield
        finally:
            connection.state.dishka_container = connection.app.state.dishka_container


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
