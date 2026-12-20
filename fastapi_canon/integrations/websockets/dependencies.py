import inspect
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol, TypeAliasType, cast, get_origin

from fastapi_canon.routing import Inject as Inject
from fastapi_canon.routing.injection import (
    IdentityScope,
    injected_dependency,
    is_scope_factory,
)


class RpcResolver(Protocol):
    async def resolve[DependencyT](
        self,
        dependency: type[DependencyT],
    ) -> DependencyT:
        """Return an instance of the requested dependency."""


class RpcResolverScope(Protocol):
    def __call__(
        self,
        resolver: RpcResolver,
    ) -> AbstractAsyncContextManager[RpcResolver]:
        """Open a nested resolver scope for one RPC operation."""


@dataclass(frozen=True, slots=True)
class RpcInjectedParameter:
    name: str
    dependency: type[Any]


class EmptyResolver(RpcResolver):
    async def resolve[DependencyT](self, dependency: type[DependencyT]) -> DependencyT:
        raise LookupError(
            f"No RPC resolver is configured for dependency {dependency!r}"
        )


type RpcResolverLike = RpcResolver | Callable[[type[Any]], Awaitable[Any] | Any]


class FunctionResolver(RpcResolver):
    def __init__(self, function: Callable[[type[Any]], Awaitable[Any] | Any]) -> None:
        self._function = function

    async def resolve[DependencyT](self, dependency: type[DependencyT]) -> DependencyT:
        value = self._function(dependency)
        return cast(DependencyT, await value if inspect.isawaitable(value) else value)


class ContextResolver(RpcResolver):
    def __init__(
        self,
        resolver: RpcResolver,
        values: Mapping[type[Any], object],
    ) -> None:
        self._resolver = resolver
        self._values = dict(values)

    @property
    def resolver(self) -> RpcResolver:
        return self._resolver

    @property
    def values(self) -> Mapping[type[Any], object]:
        return self._values

    async def resolve[DependencyT](self, dependency: type[DependencyT]) -> DependencyT:
        identities = self._values.get(IdentityScope)
        if isinstance(identities, IdentityScope) and dependency in identities:
            return cast(DependencyT, identities.get(dependency))
        if dependency in self._values:
            return cast(DependencyT, self._values[dependency])
        return await self._resolver.resolve(dependency)

    @asynccontextmanager
    async def enter_scope(self) -> AsyncGenerator[RpcResolver, None]:
        async with call_scope(self._resolver) as resolver:
            yield ContextResolver(resolver, self._values)


def resolver_with_context(
    resolver: RpcResolverLike | None,
    context: object | Mapping[type[Any], object] | None,
) -> RpcResolver:
    resolved = as_resolver(resolver)
    values = context_values(context)
    return ContextResolver(resolved, values) if values else resolved


def as_resolver(value: RpcResolverLike | None) -> RpcResolver:
    if value is None:
        return EmptyResolver()
    if hasattr(value, "resolve"):
        return cast(RpcResolver, value)
    if callable(value):
        return FunctionResolver(value)
    raise TypeError("resolver must implement resolve() or be callable")


@asynccontextmanager
async def call_scope(resolver: RpcResolver) -> AsyncGenerator[RpcResolver, None]:
    enter_scope = getattr(resolver, "enter_scope", None)
    if enter_scope is None:
        yield resolver
        return
    async with enter_scope() as scoped:
        yield scoped


@asynccontextmanager
async def connection_scope(
    resolver: RpcResolver,
    context: object | Mapping[type[Any], object] | None = None,
) -> AsyncGenerator[RpcResolver, None]:
    values = context_values(context)
    enter_connection = getattr(resolver, "enter_connection", None)
    if enter_connection is None:
        yield ContextResolver(resolver, values) if values else resolver
        return
    async with enter_connection(values) as connection_resolver:
        yield (
            ContextResolver(connection_resolver, values)
            if values
            else connection_resolver
        )


def injected_parameter(
    name: str,
    annotation: Any,
) -> RpcInjectedParameter | None:
    dependency = injected_dependency(annotation)
    if dependency is None:
        return None
    if not _concrete_dependency(dependency):
        raise TypeError(
            f"Injected RPC parameter {name!r} must name a concrete dependency type"
        )
    return RpcInjectedParameter(name=name, dependency=cast(type[Any], dependency))


def _concrete_dependency(dependency: Any) -> bool:
    if inspect.isclass(dependency):
        return True
    from fastapi_canon.integrations.websockets.sockets import RpcSocket

    while isinstance(dependency, TypeAliasType):
        dependency = dependency.__value__
    return get_origin(dependency) is RpcSocket or is_scope_factory(dependency)


def context_values(
    context: object | Mapping[type[Any], object] | None,
) -> dict[type[Any], object]:
    if context is None:
        return {}
    if isinstance(context, Mapping):
        return dict(context)
    return {type(context): context}
