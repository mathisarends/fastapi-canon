from collections.abc import Callable, Iterator
from typing import Any, NamedTuple

from dishka import (
    AsyncContainer,
    BaseScope,
    DependencyKey,
    Provider,
    Scope,
    make_async_container,
)
from dishka.dependency_source import Factory
from dishka.entities.factory_type import FactoryType
from dishka.exception_base import DishkaError
from dishka.registry import Registry

from fastapi_canon.errors import FeatureConfigurationError


class Declaration(NamedTuple):
    key: DependencyKey
    scope: BaseScope | None
    source: object


class Alias(NamedTuple):
    key: DependencyKey
    source: DependencyKey


def provided_keys(provider: Provider) -> tuple[DependencyKey, ...]:
    return (
        *(factory.key for factory in declared_factories(provider)),
        *(key for key, _ in declared_aliases(provider)),
        *context_keys(provider),
    )


def declared_factories(provider: Provider) -> Iterator[Declaration]:
    for factory in provider.factories:
        yield Declaration(
            factory.provides.with_component(provider.component),
            factory.scope,
            factory.source,
        )


def declared_aliases(provider: Provider) -> Iterator[Alias]:
    for alias in provider.aliases:
        yield Alias(
            alias.provides.with_component(provider.component),
            alias.source.with_component(provider.component),
        )


def decorated_keys(provider: Provider) -> Iterator[DependencyKey]:
    for decorator in provider.decorators:
        yield decorator.provides.with_component(provider.component)


def context_keys(
    provider: Provider, scope: Scope | None = None
) -> Iterator[DependencyKey]:
    for variable in provider.context_vars:
        if scope is None or variable.scope is scope:
            yield variable.provides.with_component(provider.component)


def make_container(providers: tuple[Provider, ...]) -> AsyncContainer | None:
    if not providers:
        return None
    try:
        return make_async_container(*providers)
    except DishkaError as error:
        msg = f"invalid Dishka provider graph: {error}"
        raise FeatureConfigurationError(msg) from error


class Registration(NamedTuple):
    key: DependencyKey
    scope: BaseScope | None
    cached: bool
    aliased: bool
    source: object


def registered_bindings(container: AsyncContainer) -> Iterator[Registration]:
    root = container
    while root.parent_container is not None:
        root = root.parent_container
    registry: Registry | None = root.registry
    while registry is not None:
        for key, factory in registry.factories.items():
            aliased = factory.type is FactoryType.ALIAS
            yield Registration(
                key, factory.scope, factory.cache, aliased, factory.source
            )
        registry = registry.child_registry


def local_keys(container: AsyncContainer) -> Iterator[DependencyKey]:
    return (key for key in container.registry.factories if key.depth == 0)


class Binding(NamedTuple):
    key: DependencyKey
    scope: BaseScope | None
    source: object
    dependencies: tuple[DependencyKey, ...]
    requirements: tuple[DependencyKey, ...]
    cached: bool
    from_context: bool
    requires_async_or_cleanup: bool


def dependency_available(
    container: AsyncContainer | None, key: DependencyKey, through_scope: Scope
) -> bool:
    return _factory(container, key, through_scope) is not None


def dependency_binding(
    container: AsyncContainer | None, key: DependencyKey, through_scope: Scope
) -> Binding | None:
    factory = _factory(container, key, through_scope)
    if container is None or factory is None:
        return None
    requires_async_or_cleanup = factory.type in (
        FactoryType.ASYNC_FACTORY,
        FactoryType.ASYNC_GENERATOR,
        FactoryType.GENERATOR,
    )
    return Binding(
        key=factory.provides,
        scope=factory.scope,
        source=factory.source,
        dependencies=(*factory.dependencies, *factory.kw_dependencies.values()),
        requirements=tuple(
            container.registry.collect_deps(factory, activation_only=False)
        ),
        cached=factory.cache,
        from_context=factory.type is FactoryType.CONTEXT,
        requires_async_or_cleanup=requires_async_or_cleanup,
    )


def _factory(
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


def original_endpoint(endpoint: Callable[..., Any]) -> Callable[..., Any]:
    return getattr(endpoint, "__dishka_orig_func__", endpoint)
