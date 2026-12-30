from __future__ import annotations

import asyncio
from collections.abc import Callable
from copy import copy
from dataclasses import dataclass
from functools import cache
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    NewType,
    TypeAliasType,
    get_args,
    get_origin,
)

from fastapi import Depends, Request
from starlette.requests import HTTPConnection

from fastapi_canon.errors import ConfigurationError, ContainerUnavailableError


@dataclass(frozen=True, slots=True)
class _GateValue:
    source: object
    value: object


class GateValues:
    def __init__(self, parent: GateValues | None = None) -> None:
        self._parent = parent
        self._supplied: dict[type, _GateValue] = {}

    def __bool__(self) -> bool:
        return bool(self._supplied) or bool(self._parent)

    def __contains__(self, value_type: type) -> bool:
        return value_type in self._supplied or (
            self._parent is not None and value_type in self._parent
        )

    @property
    def branch_values(self) -> bool:
        current: GateValues | None = self
        while current is not None and current._parent is not None:
            if current._supplied:
                return True
            current = current._parent
        return False

    def bind(self, value_type: type, source: object, value: object) -> None:
        self.check(value_type, source, value)
        self._supplied[value_type] = _GateValue(source, value)

    def check(self, value_type: type, source: object, value: object) -> None:
        if not isinstance(value, value_type):
            raise ConfigurationError(
                f"The gate must return an instance of {value_type.__name__}"
            )
        if self.bound(value_type, source) and self.get(value_type) is not value:
            raise ConfigurationError(f"Conflicting values for {value_type.__name__}")

    def bound(self, value_type: type, source: object) -> bool:
        if value_type not in self._supplied:
            return False
        if self._supplied[value_type].source is not source:
            raise ConfigurationError(f"Conflicting gates for {value_type.__name__}")
        return True

    def get(self, value_type: type) -> object:
        if value_type in self._supplied:
            return self._supplied[value_type].value
        if self._parent is None:
            raise ConfigurationError(
                f"No gate supplies {value_type.__name__}. "
                "Add its gate to requires= on this operation."
            )
        return self._parent.get(value_type)

    def values(self) -> dict[type, object]:
        inherited = {} if self._parent is None else self._parent.values()
        return inherited | {key: item.value for key, item in self._supplied.items()}

    def update(self, values: GateValues) -> None:
        self._supplied.update(values._supplied)

    def snapshot(self) -> GateValues:
        result = GateValues() if self._parent is None else self._parent.snapshot()
        result.update(self)
        return result


SessionGateValues = NewType("SessionGateValues", GateValues)


class GateScope(GateValues):
    def __init__(self, connection: HTTPConnection) -> None:
        super().__init__()
        self.connection = connection
        self.lock = asyncio.Lock()
        self.expires_at: float | None = None

    def bind(
        self,
        value_type: type,
        source: object,
        value: object,
        *,
        expires_at: Callable[[Any], float] | None = None,
    ) -> None:
        self.check(value_type, source, value)
        if expires_at is not None and self.connection.scope["type"] == "websocket":
            deadline = expires_at(value)
            if self.expires_at is None or deadline < self.expires_at:
                self.expires_at = deadline
        super().bind(value_type, source, value)


class ScopeFactory:
    _gate_values: GateValues | None = None


def bind_gate_values[T](value: T, values: GateValues | None) -> T:
    if not isinstance(value, ScopeFactory) or not values:
        return value
    bound = copy(value)
    bound._gate_values = values.snapshot()
    return bound


ADMISSION = "fastapi_canon.admission"


def is_scope_factory(dependency: Any) -> bool:
    while isinstance(dependency, TypeAliasType):
        dependency = dependency.__value__
    origin = get_origin(dependency)
    if origin is None:
        origin = dependency
    return isinstance(origin, type) and issubclass(origin, ScopeFactory)


def request_context(request: Request | None) -> dict[type[Any], object]:
    if request is None:
        values = GateValues()
        return {GateValues: values, SessionGateValues: values}
    values = gate_scope(request)
    return {
        Request: request,
        HTTPConnection: request,
        GateValues: values,
        SessionGateValues: values,
    }


def gate_scope(connection: HTTPConnection) -> GateScope:
    key = "fastapi_canon.gate_values"
    if key not in connection.scope:
        connection.scope[key] = GateScope(connection)
    scope: GateScope = connection.scope[key]
    return scope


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
        values = gate_scope(connection)
        if ADMISSION in connection.scope and dependency in values:
            return values.get(dependency)
        container = getattr(connection.state, "dishka_container", None)
        if container is None:
            raise ContainerUnavailableError(
                "Inject[...] and FromDishka[...] need a Dishka request container. "
                "Install the router with Composition(...).build(app), or call "
                "dishka.integrations.fastapi.setup_dishka(container, app)."
            )
        value = await container.get(dependency)
        return bind_gate_values(value, values)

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
    return Annotated[
        dependency, _MARKER, Depends(injected_resolver(dependency), use_cache=False)
    ]


def _name(dependency: Any) -> str:
    return str(getattr(dependency, "__name__", "dependency"))
