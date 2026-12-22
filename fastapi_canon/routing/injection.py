import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from copy import copy
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Annotated, Any, TypeAliasType, get_args, get_origin

from fastapi import Depends
from starlette.requests import HTTPConnection

from fastapi_canon.errors import ConfigurationError, ContainerUnavailableError


@dataclass(frozen=True, slots=True)
class _VerifiedIdentity:
    source: object
    value: object


class VerifiedIdentities:
    def __init__(self) -> None:
        self._verified: dict[type, _VerifiedIdentity] = {}

    def __bool__(self) -> bool:
        return bool(self._verified)

    def get(self, identity: type) -> object:
        if identity not in self._verified:
            raise ConfigurationError(
                f"Missing authentication for {identity.__name__}. Add requires= to this operation."
            )
        return self._verified[identity].value

    def values(self) -> dict[type, object]:
        return {key: pair.value for key, pair in self._verified.items()}


class IdentityScope(VerifiedIdentities):
    def __init__(self, connection: HTTPConnection) -> None:
        super().__init__()
        self.connection = connection
        self.lock = asyncio.Lock()
        self.expires_at: float | None = None

    def __contains__(self, identity: type) -> bool:
        return identity in self._verified

    def bind(
        self,
        identity: type,
        source: object,
        value: object,
        *,
        expires_at: Callable[[Any], float] | None = None,
    ) -> None:
        if not isinstance(value, identity):
            raise ConfigurationError(
                f"Authentication must return an instance of {identity.__name__}"
            )
        if self.verified(identity, source) and self.get(identity) is not value:
            raise ConfigurationError(f"Conflicting identities for {identity.__name__}")
        if expires_at is not None and self.connection.scope["type"] == "websocket":
            deadline = expires_at(value)
            if self.expires_at is None or deadline < self.expires_at:
                self.expires_at = deadline
        self._verified[identity] = _VerifiedIdentity(source, value)

    def verified(self, identity: type, source: object) -> bool:
        if identity not in self._verified:
            return False
        if self._verified[identity].source is not source:
            raise ConfigurationError(
                f"Conflicting authenticators for {identity.__name__}"
            )
        return True

    def snapshot(self) -> VerifiedIdentities:
        result = VerifiedIdentities()
        result._verified = self._verified.copy()
        return result


class ScopeFactory:
    _identities: VerifiedIdentities | None = None


def bind_identities[T](value: T, identities: VerifiedIdentities | None) -> T:
    if not isinstance(value, ScopeFactory) or not identities:
        return value
    bound = copy(value)
    bound._identities = (
        identities.snapshot() if isinstance(identities, IdentityScope) else identities
    )
    return bound


def is_scope_factory(dependency: Any) -> bool:
    while isinstance(dependency, TypeAliasType):
        dependency = dependency.__value__
    origin = get_origin(dependency)
    if origin is None:
        origin = dependency
    return isinstance(origin, type) and issubclass(origin, ScopeFactory)


def identity_scope(connection: HTTPConnection) -> IdentityScope:
    key = "fastapi_canon.identities"
    if key not in connection.scope:
        connection.scope[key] = IdentityScope(connection)
    scope: IdentityScope = connection.scope[key]
    return scope


class Admission:
    def __init__(
        self,
        resolve: Callable[[type], Awaitable[Any]],
        stack: AsyncExitStack,
        identities: IdentityScope,
    ) -> None:
        self._stack = stack
        self._resolve = resolve
        self.identities = identities

    async def resolve(self, dependency: type) -> Any:
        if dependency in self.identities:
            return self.identities.get(dependency)
        return await self._resolve(dependency)

    async def finish(self) -> None:
        await self._stack.aclose()


ADMISSION = "fastapi_canon.admission"


class _Injection:
    __slots__ = ()


_MARKER = _Injection()

if TYPE_CHECKING:
    type Inject[T] = Annotated[T, _MARKER]
else:

    class Inject:
        __slots__ = ()

        def __class_getitem__(cls, dependency: Any) -> Any:
            return _annotation(dependency)


def injected_dependency(annotation: Any) -> Any | None:
    while isinstance(annotation, TypeAliasType):
        annotation = annotation.__value__
    if get_origin(annotation) is Annotated:
        dependency, *metadata = get_args(annotation)
        if _MARKER in metadata:
            return dependency
        return injected_dependency(dependency)
    return None


def injected_resolver_dependency(dependency: object) -> Any | None:
    return getattr(dependency, "__canon_injected_dependency__", None)


def injected_resolver(dependency: Any) -> Any:
    async def resolve(connection: HTTPConnection) -> Any:
        admission: Admission | None = connection.scope.get(ADMISSION)
        if admission is not None:
            return await admission.resolve(dependency)
        container = getattr(connection.state, "dishka_container", None)
        if container is None:
            raise ContainerUnavailableError(
                "Inject[...] and FromDishka[...] need a Dishka request container. "
                "Install the router with Composition(...).build(app), or call "
                "dishka.integrations.fastapi.setup_dishka(container, app)."
            )
        value = await container.get(dependency)
        return bind_identities(value, identity_scope(connection))

    resolve.__name__ = resolve.__qualname__ = f"inject_{_name(dependency)}"
    resolve.__dict__["__canon_injected_dependency__"] = dependency
    return resolve


def _annotation(dependency: Any) -> Any:
    try:
        return _resolved_annotation(dependency)
    except TypeError:
        return _build_annotation(dependency)


@cache
def _resolved_annotation(dependency: Any) -> Any:
    return _build_annotation(dependency)


def _build_annotation(dependency: Any) -> Any:
    if isinstance(dependency, str):
        return (
            "__import__('fastapi_canon.routing.injection', fromlist=['Inject']).Inject"
            f"[{dependency}]"
        )
    return Annotated[dependency, _MARKER, Depends(injected_resolver(dependency))]


def _name(dependency: Any) -> str:
    return str(getattr(dependency, "__name__", "dependency"))
