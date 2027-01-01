from __future__ import annotations

import inspect
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import (
    AbstractAsyncContextManager,
    asynccontextmanager,
)
from dataclasses import dataclass
from inspect import (
    Parameter,
    Signature,
    isclass,
    isfunction,
    ismethod,
    signature,
    unwrap,
)
from typing import Any, Self, get_type_hints

from dishka import AsyncContainer

from fastapi_canon.errors import ContainerUnavailableError, FeatureConfigurationError
from fastapi_canon.routing import injected_dependency

from .process import LifespanState

type DeclaredLifespan = Callable[
    ...,
    Awaitable[None]
    | AsyncIterator[LifespanState | None]
    | AbstractAsyncContextManager[LifespanState | None],
]


@dataclass(frozen=True, slots=True)
class ParameterInjection:
    dependencies: tuple[tuple[str, Any], ...]
    app_parameter: Parameter | None


@dataclass(frozen=True, slots=True)
class FeatureLifespan:
    feature: str
    target: DeclaredLifespan
    injection: ParameterInjection
    check_name: str

    @classmethod
    def declared(
        cls, feature: str, lifespan: DeclaredLifespan, index: int | None
    ) -> Self:
        suffix = "" if index is None else f"[{index}]"
        owner = f"feature {feature!r} lifespan{suffix}"
        injection = callable_injection(lifespan, owner=owner)
        return cls(
            feature, lifespan, injection, f"providers.lifespan:{feature}{suffix}"
        )

    @asynccontextmanager
    async def open(
        self, container: AsyncContainer | None, app: object | None = None
    ) -> AsyncGenerator[LifespanState | None]:
        arguments = {
            name: await self._require(container).get(dependency)
            for name, dependency in self.injection.dependencies
        }
        positional: tuple[object, ...] = ()
        parameter = self.injection.app_parameter
        if app is not None and parameter is not None:
            if parameter.kind is Parameter.POSITIONAL_ONLY:
                positional = (app,)
            else:
                arguments[parameter.name] = app
        elif app is not None and not arguments and self._accepts(app):
            positional = (app,)
        result = self.target(*positional, **arguments)
        if isinstance(result, Awaitable):
            await result
            yield None
            return
        manager = (
            asynccontextmanager(lambda: result)()
            if isinstance(result, AsyncIterator)
            else result
        )
        async with manager as state:
            yield state

    def _accepts(self, app: object) -> bool:
        try:
            read_signature(self.target).bind(app)
        except TypeError:
            return False
        return True

    def _require(self, container: AsyncContainer | None) -> AsyncContainer:
        if container is None:
            raise ContainerUnavailableError(
                f"Feature {self.feature!r} lifespan uses Inject[...] and needs a "
                "Dishka container. Add providers to the Application, or call "
                "dishka.integrations.fastapi.setup_dishka(container, app)."
            )
        return container


def callable_injection(
    target: Callable[..., Any],
    *,
    owner: str,
    supplied: frozenset[str] = frozenset(),
) -> ParameterInjection:
    parameters = tuple(read_signature(target).parameters.values())
    required = tuple(
        parameter for parameter in parameters if _required(parameter, supplied)
    )
    try:
        hints = _parameter_hints(_annotated(target), parameters)
    except (NameError, TypeError) as error:
        if len(required) <= 1:
            return ParameterInjection((), None)
        msg = f"{owner} annotations cannot be resolved: {error}"
        raise FeatureConfigurationError(msg) from error
    injected = tuple(
        (parameter, dependency)
        for parameter in parameters
        if (dependency := injected_dependency(hints.get(parameter.name))) is not None
    )
    if not injected:
        return ParameterInjection((), None)
    unsupported = tuple(
        parameter.name
        for parameter, _ in injected
        if parameter.kind
        not in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY)
    )
    if unsupported:
        msg = f"{owner} must accept {', '.join(unsupported)} by keyword to inject it"
        raise FeatureConfigurationError(msg)
    names = {parameter.name for parameter, _ in injected}
    others = tuple(parameter for parameter in required if parameter.name not in names)
    if len(others) > 1:
        msg = (
            f"{owner} takes the application and "
            f"Inject[...] services; {', '.join(p.name for p in others)} are neither"
        )
        raise FeatureConfigurationError(msg)
    return ParameterInjection(
        tuple((parameter.name, dependency) for parameter, dependency in injected),
        others[0] if others else None,
    )


def read_signature(target: Callable[..., Any]) -> Signature:
    if sys.version_info >= (3, 14):
        return signature(target, annotation_format=inspect.Format.FORWARDREF)
    return signature(target)


def _parameter_hints(
    annotated: Any, parameters: tuple[Parameter, ...]
) -> dict[str, Any]:
    def holder() -> None: ...

    holder.__annotations__ = {
        parameter.name: parameter.annotation
        for parameter in parameters
        if parameter.annotation is not Parameter.empty
    }
    namespace = getattr(unwrap(annotated), "__globals__", {})
    return get_type_hints(holder, globalns=namespace, include_extras=True)


def _annotated(target: Callable[..., Any]) -> Any:
    if isfunction(target) or ismethod(target):
        return target
    if isclass(target):
        return target.__init__
    return type(target).__call__


def _required(parameter: Parameter, supplied: frozenset[str]) -> bool:
    return (
        parameter.default is Parameter.empty
        and parameter.name not in supplied
        and parameter.kind not in (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD)
    )
