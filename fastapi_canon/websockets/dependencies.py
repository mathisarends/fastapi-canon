import inspect
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import (
    Annotated,
    Any,
    Protocol,
    TypeAliasType,
    cast,
    get_args,
    get_origin,
)

from fastapi.params import Depends

from fastapi_canon.errors import ContainerUnavailableError
from fastapi_canon.routing import (
    GateScope,
    GateValues,
    Inject as Inject,
    injected_dependency,
    is_scope_factory,
)

from .sockets import Socket


class DependencyResolver(Protocol):
    async def resolve[DependencyT](
        self,
        dependency: type[DependencyT],
    ) -> DependencyT:
        """Return an instance of the requested dependency."""


@dataclass(frozen=True, slots=True)
class InjectedParameter:
    name: str
    dependency: type[Any]


class EmptyResolver(DependencyResolver):
    async def resolve[DependencyT](self, dependency: type[DependencyT]) -> DependencyT:
        raise ContainerUnavailableError(
            f"Injecting {dependency!r} needs a container. "
            "Build the application with Application(...).build(app)."
        )


class ContextResolver(DependencyResolver):
    def __init__(
        self,
        resolver: DependencyResolver,
        values: Mapping[type[Any], object],
    ) -> None:
        self._resolver = resolver
        self._values = dict(values)

    @property
    def resolver(self) -> DependencyResolver:
        return self._resolver

    @property
    def values(self) -> Mapping[type[Any], object]:
        return self._values

    async def resolve[DependencyT](self, dependency: type[DependencyT]) -> DependencyT:
        gates = self._values.get(GateScope)
        if isinstance(gates, GateScope) and dependency in gates:
            return cast(DependencyT, gates.get(dependency))
        if dependency in self._values:
            return cast(DependencyT, self._values[dependency])
        return await self._resolver.resolve(dependency)

    @asynccontextmanager
    async def enter_scope(self) -> AsyncGenerator[DependencyResolver, None]:
        async with call_scope(self._resolver) as resolver:
            yield ContextResolver(resolver, self._values)

    def supply(self, values: GateValues) -> None:
        supply_values(self._resolver, values)


def supply_values(resolver: DependencyResolver, values: GateValues) -> None:
    supply = getattr(resolver, "supply", None)
    if supply is not None:
        supply(values)


@asynccontextmanager
async def call_scope(
    resolver: DependencyResolver,
) -> AsyncGenerator[DependencyResolver, None]:
    enter_scope = getattr(resolver, "enter_scope", None)
    if enter_scope is None:
        yield resolver
        return
    async with enter_scope() as scoped:
        yield scoped


@asynccontextmanager
async def connection_scope(
    resolver: DependencyResolver, values: Mapping[type[Any], object]
) -> AsyncGenerator[DependencyResolver, None]:
    enter_connection = getattr(resolver, "enter_connection", None)
    if enter_connection is None:
        yield ContextResolver(resolver, values)
        return
    async with enter_connection(values) as connection_resolver:
        yield ContextResolver(connection_resolver, values)


def injected_parameter(
    name: str,
    annotation: Any,
) -> InjectedParameter | None:
    dependency = injected_dependency(annotation)
    if dependency is None:
        return None
    if not _concrete_dependency(dependency):
        raise TypeError(
            f"Injected parameter {name!r} must name a concrete dependency type"
        )
    return InjectedParameter(name=name, dependency=cast(type[Any], dependency))


def uses_depends(default: object, annotation: Any) -> bool:
    return any(isinstance(item, Depends) for item in (default, *_metadata(annotation)))


def _metadata(annotation: Any) -> tuple[object, ...]:
    while isinstance(annotation, TypeAliasType):
        annotation = annotation.__value__
    if get_origin(annotation) is not Annotated:
        return ()
    declared, *metadata = get_args(annotation)
    return (*metadata, *_metadata(declared))


def _concrete_dependency(dependency: Any) -> bool:
    if inspect.isclass(dependency):
        return True

    while isinstance(dependency, TypeAliasType):
        dependency = dependency.__value__
    return get_origin(dependency) is Socket or is_scope_factory(dependency)
