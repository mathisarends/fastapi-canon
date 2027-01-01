from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from inspect import isasyncgenfunction, iscoroutinefunction
from typing import Any, Literal

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Scope

from fastapi_canon.composition.lifespans import callable_injection, read_signature
from fastapi_canon.composition.scopes import background_dependency_available
from fastapi_canon.errors import (
    ConfigurationError,
    ContainerUnavailableError,
    FeatureConfigurationError,
)
from fastapi_canon.references import FieldRef

from .shutdown import Shutdown

type Role = Literal["source", "handler", "wakeup", "option", "lease"]
type Option[T] = T | Callable[..., T | None]
type Wakeup = Callable[..., asyncio.Event]

_SYNCHRONOUS_ROLES = ("wakeup", "option")


@dataclass(frozen=True, slots=True)
class Setting:
    field: FieldRef
    label: str = ""

    def bound(self, label: str) -> Setting:
        return Setting(self.field, f"{label} from {self.field.label}")

    @property
    def dependencies(self) -> tuple[type, ...]:
        return (self.field.model,)

    def validate(self, container: AsyncContainer | None, scope: Scope) -> None:
        require_dependency(container, self.field.model, scope, label=self.label)

    async def resolve[T: (int, float)](
        self, container: AsyncContainer | None, check: Callable[[T], T]
    ) -> T | None:
        assert container is not None
        settings = await container.get(self.field.model)
        try:
            value = getattr(settings, self.field.name)
        except AttributeError:
            raise FeatureConfigurationError(f"{self.label} is missing") from None
        try:
            return None if value is None else check(value)
        except (ConfigurationError, TypeError, OverflowError):
            raise FeatureConfigurationError(
                f"{self.label} has an invalid value"
            ) from None


class Invocation:
    def __init__(
        self,
        target: Callable[..., Any],
        *,
        positional: bool = False,
        role: Role = "handler",
    ) -> None:
        self.target = target
        self.name = getattr(target, "__qualname__", type(target).__qualname__)
        self._label = f"Background {role} {self.name}"
        kind = call_kind(target)
        self.managed = kind == "generator"
        self._sync = kind == "sync"
        self._validate_role(role)
        self._target: Callable[..., Any] = (
            asynccontextmanager(target) if self.managed else target
        )
        dependencies = bound_dependencies(
            target, label=self._label, positional=positional
        )
        self._bind(dependencies, role)

    @property
    def cooperative(self) -> bool:
        return bool(self._signals)

    @property
    def dependencies(self) -> tuple[Any, ...]:
        return tuple(dependency for _, dependency in self._dependencies)

    def validate(self, container: AsyncContainer | None, scope: Scope) -> None:
        for _, dependency in self._dependencies:
            require_dependency(container, dependency, scope, label=self._label)

    async def invoke(
        self,
        container: AsyncContainer | None,
        *args: object,
        shutdown: Shutdown | None = None,
    ) -> Any:
        services = {}
        if container is not None:
            services = {
                name: await container.get(dependency)
                for name, dependency in self._dependencies
            }
        if self._signals:
            assert shutdown is not None
            services.update(dict.fromkeys(self._signals, shutdown))
        result = self._target(*args, **services)
        if self.managed or self._sync:
            return result
        return await result

    def _bind(self, dependencies: tuple[tuple[str, Any], ...], role: Role) -> None:
        self._signals = tuple(
            name
            for name, dependency in dependencies
            if role == "handler" and dependency is Shutdown
        )
        self._dependencies = tuple(
            (name, dependency)
            for name, dependency in dependencies
            if name not in self._signals
        )

    def _validate_role(self, role: str) -> None:
        if self.managed and role != "source":
            raise FeatureConfigurationError("Only a background source may yield items")
        synchronous = role in _SYNCHRONOUS_ROLES
        if self._sync != synchronous:
            expected = "synchronous" if synchronous else "asynchronous"
            raise FeatureConfigurationError(f"{self._label} must be {expected}")


class SharedEvent:
    def __init__(self, event: type[asyncio.Event]) -> None:
        self.name = event.__qualname__
        self._label = f"Background wakeup {self.name}"
        self._event = event

    @property
    def dependencies(self) -> tuple[type, ...]:
        return (self._event,)

    def validate(self, container: AsyncContainer | None, scope: Scope) -> None:
        require_dependency(container, self._event, scope, label=self._label)

    async def invoke(self, container: AsyncContainer | None) -> asyncio.Event:
        if container is None:
            raise ContainerUnavailableError(f"{self._label} needs a container")
        return await container.get(self._event)


def wakeup_invocation(
    target: Wakeup | None,
) -> Invocation | SharedEvent | None:
    if not isinstance(target, type):
        return optional_invocation(target, role="wakeup")
    if target is asyncio.Event or not issubclass(target, asyncio.Event):
        raise FeatureConfigurationError(
            "Background wakeup must be an asyncio.Event subclass with an APP provider "
            "or a factory that returns the shared event"
        )
    return SharedEvent(target)


def optional_invocation(
    target: Callable[..., Any] | None, *, role: Role
) -> Invocation | None:
    return Invocation(target, role=role) if target is not None else None


type GraceSeconds = float | Invocation | Setting


def declared_grace(
    grace_seconds: Option[float] | Invocation | Setting,
) -> GraceSeconds:
    if isinstance(grace_seconds, Invocation | Setting):
        return grace_seconds
    return bind_option(
        declared_option(grace_seconds, nonnegative_grace), "grace_seconds"
    )


def declared_option[T: (int, float)](
    option: Option[T], check: Callable[[T], T]
) -> T | Invocation | Setting:
    if isinstance(option, FieldRef):
        return Setting(option)
    return Invocation(option, role="option") if callable(option) else check(option)


async def resolved_option[T: (int, float)](
    option: T | Invocation | Setting | None,
    container: AsyncContainer | None,
    check: Callable[[T], T],
) -> T | None:
    if isinstance(option, Setting):
        return await option.resolve(container, check)
    if not isinstance(option, Invocation):
        return option
    value = await option.invoke(container)
    return None if value is None else check(value)


def bind_option[T](option: T, label: str) -> T | Setting:
    return option.bound(label) if isinstance(option, Setting) else option


def option_dependencies(*options: object) -> Iterator[Any]:
    for option in options:
        if isinstance(option, Invocation | SharedEvent | Setting):
            yield from option.dependencies


def call_kind(target: Callable[..., Any]) -> Literal["sync", "async", "generator"]:
    if not callable(target):
        raise FeatureConfigurationError("Expected a callable")
    call = type(target).__call__
    if isasyncgenfunction(target) or isasyncgenfunction(call):
        return "generator"
    if iscoroutinefunction(target) or iscoroutinefunction(call):
        return "async"
    return "sync"


def positive_concurrency(value: int) -> int:
    if type(value) is not int or value < 1:
        raise ConfigurationError("concurrency must be a positive integer")
    return value


def nonnegative_grace(seconds: float) -> float:
    if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds < 0:
        raise ConfigurationError("grace_seconds must be finite and nonnegative")
    return seconds


def positive_delay(seconds: float) -> float:
    return _positive_seconds(seconds, "Background delay")


def positive_ttl(seconds: float) -> float:
    return _positive_seconds(seconds, "ttl_seconds")


def require_dependency(
    container: AsyncContainer | None, dependency: Any, scope: Scope, *, label: str
) -> None:
    key = DependencyKey(dependency, DEFAULT_COMPONENT)
    if not background_dependency_available(container, key, scope):
        msg = (
            f"{label} cannot resolve {dependency!r} in {scope.name} scope. "
            "Check the provider and its dependencies. Background handlers have no "
            "request context."
        )
        raise FeatureConfigurationError(msg)


def bound_dependencies(
    target: Callable[..., Any], *, label: str, positional: bool
) -> tuple[tuple[str, Any], ...]:
    dependencies = tuple(callable_injection(target, owner=label).dependencies)
    arguments = [None] if positional else []
    try:
        read_signature(target).bind(*arguments, **dict(dependencies))
    except TypeError as error:
        msg = f"{label} expects Inject[...] dependencies: {error}"
        raise FeatureConfigurationError(msg) from error
    return dependencies


def _positive_seconds(seconds: float, label: str) -> float:
    if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds <= 0:
        raise ConfigurationError(f"{label} must be finite and positive")
    return seconds
