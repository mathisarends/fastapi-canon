from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from inspect import iscoroutinefunction
from typing import TYPE_CHECKING, cast

from dishka import (
    Provider,
)
from fastapi import APIRouter
from starlette.types import ExceptionHandler

from fastapi_canon.composition.background import Background
from fastapi_canon.composition.errors import collect_router_errors, merge_errors
from fastapi_canon.composition.lifespans import DeclaredLifespan, lifespan_injection
from fastapi_canon.diagnostics import (
    FeatureCheck,
)
from fastapi_canon.error import AnyError, ErrorRegistry
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError
from fastapi_canon.integration import Integration, IntegrationPart
from fastapi_canon.routing.declarations import normalize_raises
from fastapi_canon.routing.http import CanonRouter

if TYPE_CHECKING:
    from fastapi_canon.websockets import WebSocket


@dataclass(frozen=True, slots=True, init=False)
class Feature:
    name: str
    routers: tuple[APIRouter, ...]
    sockets: tuple[WebSocket, ...]
    all_routers: tuple[APIRouter, ...] = field(init=False, repr=False, compare=False)
    background: tuple[Background, ...]
    providers: tuple[Provider | Callable[[], Provider], ...]
    integrations: tuple[IntegrationPart, ...]
    errors: tuple[AnyError, ...]
    exception_handlers: Mapping[type[Exception], ExceptionHandler]
    lifespan: DeclaredLifespan | None
    checks: tuple[FeatureCheck, ...]

    def __init__(
        self,
        *,
        name: str,
        routers: Sequence[APIRouter] = (),
        sockets: Sequence[WebSocket] = (),
        background: Sequence[Background] = (),
        providers: Sequence[Provider | Callable[[], Provider]] = (),
        integrations: Sequence[IntegrationPart] = (),
        errors: Sequence[AnyError] = (),
        exception_handlers: Mapping[type[Exception], ExceptionHandler] | None = None,
        lifespan: DeclaredLifespan | None = None,
        checks: Sequence[FeatureCheck] = (),
    ) -> None:
        normalized_checks = tuple(checks)
        if not all(
            callable(check)
            and not iscoroutinefunction(check)
            and not iscoroutinefunction(type(check).__call__)
            for check in normalized_checks
        ):
            raise FeatureConfigurationError(
                "checks must contain synchronous callable functions"
            )
        object.__setattr__(self, "checks", normalized_checks)
        normalized_name = _validate_feature_name(name)
        normalized_routers = unique_instances(
            routers, APIRouter, f"feature {normalized_name!r} routers"
        )
        normalized_sockets = _sockets(sockets, feature_name=normalized_name)
        all_routers = (*normalized_routers, *map(_socket_router, normalized_sockets))
        normalized_background = unique_instances(
            background, Background, f"feature {normalized_name!r} background"
        )
        normalized_providers = unique_provider_sources(
            providers, owner=f"feature {normalized_name!r} providers"
        )
        normalized_parts = _integration_parts(
            integrations, f"feature {normalized_name!r} integrations"
        )
        normalized_handlers = _normalize_handlers(
            exception_handlers, feature_name=normalized_name
        )
        raw_lifespan: object = lifespan
        try:
            listed = normalize_raises(
                errors, parameter=f"feature {normalized_name!r} errors"
            )
        except ErrorConfigurationError as error:
            raise FeatureConfigurationError(str(error)) from error
        if raw_lifespan is not None and not callable(raw_lifespan):
            msg = f"feature {normalized_name!r} lifespan must be callable or None"
            raise FeatureConfigurationError(msg)
        if lifespan is not None:
            lifespan_injection(lifespan, feature_name=normalized_name)

        router_errors = collect_router_errors(all_routers, feature_name=normalized_name)
        merge_errors(
            tuple(
                (normalized_name, registry)
                for registry in (
                    ErrorRegistry(errors=listed) if listed else None,
                    router_errors,
                )
                if registry is not None
            ),
            name=normalized_name,
            type_base=None,
        )

        object.__setattr__(self, "name", normalized_name)
        object.__setattr__(self, "routers", normalized_routers)
        object.__setattr__(self, "sockets", normalized_sockets)
        object.__setattr__(self, "all_routers", all_routers)
        object.__setattr__(self, "background", normalized_background)
        object.__setattr__(self, "providers", normalized_providers)
        object.__setattr__(self, "integrations", normalized_parts)
        object.__setattr__(self, "errors", listed)
        object.__setattr__(self, "exception_handlers", normalized_handlers)
        object.__setattr__(self, "lifespan", lifespan)

    @property
    def error_registry(self) -> ErrorRegistry | None:
        router_errors = collect_router_errors(self.all_routers, feature_name=self.name)
        return merge_errors(
            tuple(
                (self.name, registry)
                for registry in (
                    ErrorRegistry(errors=self.errors) if self.errors else None,
                    router_errors,
                )
                if registry is not None
            ),
            name=self.name,
            type_base=None,
        )


@dataclass(frozen=True, slots=True, init=False)
class ErrorOptions:
    type_base: str | None
    registry_name: str | None
    include_validation_error: bool
    include_http_exceptions: bool
    include_unhandled_error: bool

    def __init__(
        self,
        *,
        type_base: str | None = None,
        registry_name: str | None = "application",
        include_validation_error: bool = True,
        include_http_exceptions: bool = True,
        include_unhandled_error: bool = True,
    ) -> None:
        try:
            validated = ErrorRegistry(
                errors=[], type_base=type_base, name=registry_name
            )
        except ErrorConfigurationError as error:
            raise FeatureConfigurationError(str(error)) from error
        validate_bool(include_validation_error, "include_validation_error")
        validate_bool(include_http_exceptions, "include_http_exceptions")
        validate_bool(include_unhandled_error, "include_unhandled_error")
        object.__setattr__(self, "type_base", validated.type_base)
        object.__setattr__(self, "registry_name", validated.name)
        object.__setattr__(
            self,
            "include_validation_error",
            include_validation_error,
        )
        object.__setattr__(self, "include_http_exceptions", include_http_exceptions)
        object.__setattr__(self, "include_unhandled_error", include_unhandled_error)


def _sockets(
    sockets: Sequence[WebSocket], *, feature_name: str
) -> tuple[WebSocket, ...]:
    if not sockets:
        return ()
    from fastapi_canon.websockets import WebSocket

    return unique_instances(sockets, WebSocket, f"feature {feature_name!r} sockets")


def _socket_router(socket: WebSocket) -> APIRouter:
    from fastapi_canon.websockets.adapters.mount import mount_websocket

    router = CanonRouter()
    mount_websocket(router, socket)
    return router


def unique_instances[ItemT](
    values: Sequence[object], expected_type: type[ItemT], parameter: str
) -> tuple[ItemT, ...]:
    result: list[ItemT] = []
    seen: set[int] = set()
    for index, value in enumerate(values):
        if not isinstance(value, expected_type):
            msg = f"{parameter}[{index}] must be a {expected_type.__name__} instance"
            raise FeatureConfigurationError(msg)
        if id(value) in seen:
            msg = f"{parameter}[{index}] duplicates an earlier instance"
            raise FeatureConfigurationError(msg)
        seen.add(id(value))
        result.append(value)
    return tuple(result)


def validate_unique_feature_names(features: tuple[Feature, ...]) -> None:
    seen: dict[str, int] = {}
    for index, feature in enumerate(features):
        previous = seen.get(feature.name)
        if previous is not None:
            msg = (
                f"feature name {feature.name!r} is duplicated at "
                f"features[{previous}] and features[{index}]"
            )
            raise FeatureConfigurationError(msg)
        seen[feature.name] = index


def unique_provider_sources(
    values: Sequence[Provider | Callable[[], Provider]], *, owner: str
) -> tuple[Provider | Callable[[], Provider], ...]:
    result: list[Provider | Callable[[], Provider]] = []
    seen: set[int] = set()
    for index, value in enumerate(values):
        raw_value: object = value
        if not isinstance(raw_value, Provider) and not callable(raw_value):
            msg = (
                f"{owner}[{index}] must be a Provider "
                "instance, Provider class, or zero-argument provider factory"
            )
            raise FeatureConfigurationError(msg)
        if id(value) in seen:
            msg = f"{owner}[{index}] duplicates an earlier provider source"
            raise FeatureConfigurationError(msg)
        seen.add(id(value))
        result.append(value)
    return tuple(result)


def validate_bool(value: object, parameter: str) -> None:
    if not isinstance(value, bool):
        msg = f"{parameter} must be a bool"
        raise FeatureConfigurationError(msg)


def _integration_parts(
    values: Sequence[object], parameter: str
) -> tuple[IntegrationPart, ...]:
    if not isinstance(values, Sequence) or isinstance(values, str):
        msg = f"{parameter} must be a list of integration parts"
        raise FeatureConfigurationError(msg)
    result: list[IntegrationPart] = []
    seen: set[int] = set()
    for index, value in enumerate(values):
        integration = getattr(type(value), "integration", None)
        if not isinstance(integration, type) or not issubclass(
            integration, Integration
        ):
            msg = (
                f"{parameter}[{index}] must be an integration part whose class "
                "names its Integration"
            )
            raise FeatureConfigurationError(msg)
        if id(value) in seen:
            msg = f"{parameter}[{index}] duplicates an earlier instance"
            raise FeatureConfigurationError(msg)
        seen.add(id(value))
        result.append(cast(IntegrationPart, value))
    return tuple(result)


def _validate_optional_string(value: object, parameter: str) -> None:
    if value is not None and not isinstance(value, str):
        msg = f"{parameter} must be a string or None"
        raise FeatureConfigurationError(msg)


def _validate_feature_name(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\r" in value
        or "\n" in value
    ):
        msg = "feature name must be a non-empty, single-line string"
        raise FeatureConfigurationError(msg)
    return value


def _normalize_handlers(
    handlers: Mapping[type[Exception], ExceptionHandler] | None, *, feature_name: str
) -> Mapping[type[Exception], ExceptionHandler]:
    raw_handlers: object = handlers
    if raw_handlers is None:
        return _HandlerMap({})
    if not isinstance(raw_handlers, Mapping):
        msg = (
            f"feature {feature_name!r} exception_handlers must be a mapping of "
            "exception classes to handlers"
        )
        raise FeatureConfigurationError(msg)
    normalized: dict[type[Exception], ExceptionHandler] = {}
    for exception, handler in raw_handlers.items():
        if not isinstance(exception, type) or not issubclass(exception, Exception):
            msg = (
                f"feature {feature_name!r} exception_handlers keys must be "
                "Exception subclasses"
            )
            raise FeatureConfigurationError(msg)
        if not callable(handler):
            msg = (
                f"feature {feature_name!r} exception handler for "
                f"{exception.__qualname__} must be callable"
            )
            raise FeatureConfigurationError(msg)
        normalized[exception] = handler
    return _HandlerMap(normalized)


class _HandlerMap(Mapping[type[Exception], ExceptionHandler]):
    __slots__ = ("_handlers",)

    def __init__(self, handlers: dict[type[Exception], ExceptionHandler]) -> None:
        self._handlers = dict(handlers)

    def __getitem__(self, key: type[Exception]) -> ExceptionHandler:
        return self._handlers[key]

    def __iter__(self) -> Iterator[type[Exception]]:
        return iter(self._handlers)

    def __len__(self) -> int:
        return len(self._handlers)

    def __hash__(self) -> int:
        return hash(tuple(self._handlers.items()))

    def __repr__(self) -> str:
        return repr(self._handlers)
