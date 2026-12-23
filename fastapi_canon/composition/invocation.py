from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from contextlib import asynccontextmanager
from inspect import isasyncgenfunction, iscoroutinefunction
from typing import Any, Literal

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Scope

from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError

from .lifespans import callable_injection, read_signature
from .scopes import background_dependency_available

type Role = Literal["source", "handler", "wakeup"]


class Invocation:
    def __init__(
        self,
        target: Callable[..., Any],
        *,
        positional: bool = False,
        role: Role = "handler",
    ) -> None:
        self.name = getattr(target, "__qualname__", type(target).__qualname__)
        self._label = f"Background {role} {self.name}"
        kind = call_kind(target)
        self.managed = kind == "generator"
        self._sync = kind == "sync"
        self._validate_role(role)
        self._target: Callable[..., Any] = (
            asynccontextmanager(target) if self.managed else target
        )
        self._dependencies: tuple[tuple[str, Any], ...]
        if _is_signal_class(target, role):
            self._target = _shared_signal
            self._dependencies = (("signal", target),)
            return
        self._dependencies = _bound_dependencies(
            target, label=self._label, positional=positional
        )

    def validate(self, container: AsyncContainer | None, scope: Scope) -> None:
        for _, dependency in self._dependencies:
            key = DependencyKey(dependency, DEFAULT_COMPONENT)
            if not background_dependency_available(container, key, scope):
                msg = (
                    f"{self._label} cannot resolve {dependency!r} in {scope.name} scope. "
                    "Check the provider and its dependencies. Background handlers have no request context."
                )
                raise FeatureConfigurationError(msg)

    async def invoke(self, container: AsyncContainer | None, *args: object) -> Any:
        services = {}
        if container is not None:
            services = {
                name: await container.get(dependency)
                for name, dependency in self._dependencies
            }
        result = self._target(*args, **services)
        if self.managed or self._sync:
            return result
        return await result

    def _validate_role(self, role: str) -> None:
        if self.managed and role != "source":
            raise FeatureConfigurationError("Only a background source may yield items")
        if self._sync != (role == "wakeup"):
            expected = "synchronous" if role == "wakeup" else "asynchronous"
            raise FeatureConfigurationError(f"{self._label} must be {expected}")


def optional_invocation(
    target: Callable[..., Any] | None, *, role: Role
) -> Invocation | None:
    return Invocation(target, role=role) if target is not None else None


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


def positive_delay(seconds: float) -> float:
    if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds <= 0:
        raise ConfigurationError("Background delay must be finite and positive")
    return seconds


def _bound_dependencies(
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


def _is_signal_class(target: Callable[..., Any], role: Role) -> bool:
    if role != "wakeup" or not isinstance(target, type):
        return False
    if target is asyncio.Event or not issubclass(target, asyncio.Event):
        raise FeatureConfigurationError(
            "Use an asyncio.Event subclass or pass a wakeup factory"
        )
    return True


def _shared_signal(signal: asyncio.Event) -> asyncio.Event:
    return signal
