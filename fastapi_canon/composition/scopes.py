from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass
from inspect import getattr_static, iscoroutinefunction

from dishka import AsyncContainer, DependencyKey, Provider, Scope
from dishka.dependency_source import Factory
from dishka.entities.factory_type import FactoryType
from dishka.integrations.starlette import ContainerMiddleware
from fastapi import APIRouter, Depends, FastAPI, Request
from starlette.requests import HTTPConnection
from starlette.types import Receive, Send
from starlette.types import Scope as ASGIScope

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing import (
    ScopeFactory,
    VerifiedIdentities,
    bind_identities,
    identity_scope,
)


def identity_provider(identities: frozenset[type]) -> Provider:
    provider = Provider(scope=Scope.REQUEST)
    provider.from_context(VerifiedIdentities)
    for identity in identities:
        provider.provide(_identity_factory(identity), provides=identity)
    return provider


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
        context = (
            {VerifiedIdentities: self._identities}
            if self._identities is not None
            else None
        )
        async with self._container(context=context, scope=Scope.REQUEST) as scoped:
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
        scope = bind_identities(self._scope, self._identities)
        async with scope() as use_case:
            return await use_case(*args, **kwargs)


def _validate_scoped(container: AsyncContainer, use_case: type) -> None:
    if container.scope is not Scope.APP:
        raise ConfigurationError("Scoped requires the application APP container")
    if not _is_async_use_case(use_case):
        raise TypeError("Scoped requires a use case with async __call__")


def _is_async_use_case(use_case: type) -> bool:
    return iscoroutinefunction(getattr_static(use_case, "__call__", None))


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
        use_case = target.type_hint
        if not isinstance(use_case, type) or not _is_async_use_case(use_case):
            continue
        source = target
        seen: set[DependencyKey] = set()
        while source in aliases and source not in seen:
            seen.add(source)
            source = aliases[source]
        if source in available:
            key = target.replace(Scoped[use_case])  # type: ignore[valid-type]  # The registered class forms a runtime Dishka key.
            factories[key] = _ScopedFactory(target)
    return factories


class _SocketScopeMiddleware(ContainerMiddleware):
    async def __call__(self, scope: ASGIScope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            await self.app(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)


def dependency_available(
    container: AsyncContainer | None, key: DependencyKey, through_scope: Scope
) -> bool:
    return _dependency_factory(container, key, through_scope) is not None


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
        factory = _dependency_factory(container, current, scope)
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


def _dependency_factory(
    container: AsyncContainer | None, key: DependencyKey, through_scope: Scope
) -> Factory | None:
    if container is None:
        return None
    parent: AsyncContainer | None = container
    while parent is not None:
        if (factory := parent.registry.get_factory(key)) is not None:
            return factory
        parent = parent.parent_container
    if container.scope is through_scope:
        return None
    registry = container.registry.child_registry
    while registry is not None:
        if (factory := registry.get_factory(key)) is not None:
            return factory
        if registry.scope is through_scope:
            break
        registry = registry.child_registry
    return None


async def _http_request_scope(
    connection: HTTPConnection,
) -> AsyncGenerator[None]:
    if not isinstance(connection, Request):
        yield
        return
    async with connection.app.state.dishka_container(
        {
            Request: connection,
            HTTPConnection: connection,
            VerifiedIdentities: identity_scope(connection),
        },
        scope=Scope.REQUEST,
    ) as container:
        connection.state.dishka_container = container
        try:
            yield
        finally:
            connection.state.dishka_container = connection.app.state.dishka_container


def _identity_factory(identity: type) -> Callable[[VerifiedIdentities], object]:
    def resolve(scope: VerifiedIdentities) -> object:
        return scope.get(identity)

    return resolve
