from __future__ import annotations

import sys
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    AsyncExitStack,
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
from typing import Any, get_type_hints

from fastapi import FastAPI
from starlette.types import Lifespan

from fastapi_canon.errors import ContainerUnavailableError, FeatureConfigurationError
from fastapi_canon.openapi import validate_openapi_contracts
from fastapi_canon.routing import (
    injected_dependency,
)

type DeclaredLifespan = Callable[
    ..., AbstractAsyncContextManager[Mapping[str, Any] | None]
]

type ApplicationLifespan = Callable[
    [FastAPI], AbstractAsyncContextManager[Mapping[str, Any] | None]
]


@dataclass(frozen=True, slots=True)
class ParameterInjection:
    dependencies: tuple[tuple[str, Any], ...]
    app_parameter: Parameter | None


def compose_lifespan(
    original: Lifespan[FastAPI],
    feature_lifespans: tuple[ApplicationLifespan, ...],
    *,
    logging: Callable[[], AbstractContextManager[None]],
    close: Callable[[], Awaitable[None]],
) -> Lifespan[FastAPI]:
    @asynccontextmanager
    # smelt: ignore-next[typing/untyped-dict-return] -- Starlette lifespan state
    async def composed(app: FastAPI) -> AsyncGenerator[Mapping[str, Any], None]:
        async with AsyncExitStack() as stack:
            try:
                stack.enter_context(logging())
            finally:
                stack.push_async_callback(close)
            validate_openapi_contracts(app)
            states: list[Mapping[str, object]] = []
            original_state = await stack.enter_async_context(original(app))
            if original_state is not None:
                states.append(original_state)
            for lifespan in feature_lifespans:
                state = await stack.enter_async_context(lifespan(app))
                if state is not None:
                    states.append(state)
            merged_state: dict[str, object] = {}
            for state in states:
                merged_state.update(state)
            yield merged_state

    return composed


def bind_lifespan(
    lifespan: DeclaredLifespan, *, feature_name: str
) -> ApplicationLifespan:
    injection = lifespan_injection(lifespan, feature_name=feature_name)
    if not injection.dependencies:
        return lifespan

    @asynccontextmanager
    # smelt: ignore-next[typing/untyped-dict-return] -- Starlette lifespan state
    async def injected(app: FastAPI) -> AsyncGenerator[Mapping[str, Any] | None]:
        container = getattr(app.state, "dishka_container", None)
        if container is None:
            raise ContainerUnavailableError(
                f"Feature {feature_name!r} lifespan uses Inject[...] and needs a "
                "Dishka container. Add providers to the Composition, or call "
                "dishka.integrations.fastapi.setup_dishka(container, app)."
            )
        arguments = {
            name: await container.get(dependency)
            for name, dependency in injection.dependencies
        }
        positional: tuple[FastAPI, ...] = ()
        parameter = injection.app_parameter
        if parameter is not None and parameter.kind is Parameter.POSITIONAL_ONLY:
            positional = (app,)
        elif parameter is not None:
            arguments[parameter.name] = app
        async with lifespan(*positional, **arguments) as state:
            yield state

    return injected


def lifespan_injection(
    lifespan: DeclaredLifespan, *, feature_name: str
) -> ParameterInjection:
    return callable_injection(lifespan, owner=f"feature {feature_name!r} lifespan")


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
        from inspect import Format

        return signature(target, annotation_format=Format.FORWARDREF)
    return signature(target)


# smelt: ignore-next[typing/untyped-dict-return] -- get_type_hints result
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
