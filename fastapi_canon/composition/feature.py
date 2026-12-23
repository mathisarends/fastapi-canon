from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from inspect import iscoroutinefunction
from typing import TYPE_CHECKING

from dishka import (
    Provider,
)
from fastapi import APIRouter
from starlette.types import ExceptionHandler

from fastapi_canon.diagnostics import (
    FeatureCheck,
)
from fastapi_canon.error import AnyError, ErrorRegistry
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError
from fastapi_canon.integration import (
    DatabaseIntegration,
    Integration,
    IntegrationPart,
    McpIntegration,
    McpPart,
    SqlTable,
    TelemetryIntegration,
    TelemetryPart,
    WebRtcIntegration,
    WebRtcPart,
    integration_kind,
)

from .background import Background
from .errors import (
    declared_errors,
    exception_handler_map,
    feature_error_registry,
)
from .lifespans import DeclaredLifespan, lifespan_injection
from .settings import feature_contributions
from .sockets import socket_router, websocket_type

if TYPE_CHECKING:
    from fastapi_canon.websockets.namespace import WebSocket


@dataclass(frozen=True, slots=True, init=False)
class Feature:
    name: str
    routers: tuple[APIRouter, ...]
    sockets: tuple[WebSocket, ...]
    all_routers: tuple[APIRouter, ...] = field(init=False, repr=False, compare=False)
    background: tuple[Background, ...]
    providers: tuple[Provider | Callable[[], Provider], ...]
    tables: tuple[type | SqlTable, ...]
    instrumentation: tuple[type | TelemetryPart, ...]
    mcp: tuple[McpPart, ...]
    webrtc: tuple[WebRtcPart, ...]
    integrations: tuple[IntegrationPart, ...]
    all_integrations: tuple[IntegrationPart, ...] = field(
        init=False, repr=False, compare=False
    )
    errors: tuple[AnyError, ...]
    exception_handlers: Mapping[type[Exception], ExceptionHandler]
    lifespan: DeclaredLifespan | None
    checks: tuple[FeatureCheck, ...]

    # smelt: ignore-next[complexity/excess-constructor-parameters] -- expose typed feature contributions as named options
    def __init__(
        self,
        *,
        name: str,
        routers: Sequence[APIRouter] = (),
        sockets: Sequence[WebSocket] = (),
        background: Sequence[Background] = (),
        providers: Sequence[Provider | Callable[[], Provider]] = (),
        errors: Sequence[AnyError] = (),
        exception_handlers: Mapping[type[Exception], ExceptionHandler] | None = None,
        lifespan: DeclaredLifespan | None = None,
        checks: Sequence[FeatureCheck] = (),
        tables: Sequence[type | SqlTable] = (),
        instrumentation: Sequence[type | TelemetryPart] = (),
        mcp: Sequence[McpPart] = (),
        webrtc: Sequence[WebRtcPart] = (),
        integrations: Sequence[IntegrationPart] = (),
    ) -> None:
        object.__setattr__(self, "checks", _normalize_checks(checks))
        feature_name = _validate_feature_name(name)
        owner = f"feature {feature_name!r}"
        declared_routers = unique_instances(routers, APIRouter, f"{owner} routers")
        declared_sockets = _declared_sockets(sockets, owner=owner)
        all_routers = (*declared_routers, *map(socket_router, declared_sockets))
        declared = declared_errors(errors, owner=owner)
        object.__setattr__(self, "name", feature_name)
        object.__setattr__(self, "routers", declared_routers)
        object.__setattr__(self, "sockets", declared_sockets)
        object.__setattr__(self, "all_routers", all_routers)
        object.__setattr__(
            self,
            "background",
            unique_instances(background, Background, f"{owner} background"),
        )
        object.__setattr__(
            self,
            "providers",
            unique_provider_sources(providers, owner=f"{owner} providers"),
        )
        contributions = feature_contributions(
            owner=owner,
            tables=tables,
            instrumentation=instrumentation,
            mcp=mcp,
            webrtc=webrtc,
            integrations=integrations,
        )
        for item in fields(contributions):
            object.__setattr__(self, item.name, getattr(contributions, item.name))
        object.__setattr__(
            self,
            "exception_handlers",
            exception_handler_map(exception_handlers, owner=owner),
        )
        object.__setattr__(self, "errors", declared)
        object.__setattr__(
            self, "lifespan", _validate_lifespan(lifespan, feature_name=feature_name)
        )
        feature_error_registry(
            feature_name, all_routers, declared, parts=self.all_integrations
        )

    @property
    def error_registry(self) -> ErrorRegistry | None:
        return feature_error_registry(
            self.name, self.all_routers, self.errors, parts=self.all_integrations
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


def feature_for_test(
    feature: Feature, *, selected: bool, enabled: frozenset[type[Integration]]
) -> Feature:
    if selected:
        kinds = {
            integration_kind(part.integration) for part in feature.all_integrations
        }
        if kinds <= enabled:
            return feature
        integrations = tuple(
            part for part in feature.integrations if part.integration in enabled
        )
        return replace(
            feature,
            tables=feature.tables if DatabaseIntegration in enabled else (),
            instrumentation=(
                feature.instrumentation if TelemetryIntegration in enabled else ()
            ),
            mcp=feature.mcp if McpIntegration in enabled else (),
            webrtc=feature.webrtc if WebRtcIntegration in enabled else (),
            integrations=integrations,
        )
    registry = feature.error_registry
    return Feature(
        name=feature.name,
        providers=feature.providers,
        errors=tuple(registry) if registry is not None else (),
        exception_handlers=feature.exception_handlers,
    )


def _declared_sockets(
    sockets: Sequence[WebSocket], *, owner: str
) -> tuple[WebSocket, ...]:
    if not sockets:
        return ()
    return unique_instances(sockets, websocket_type(), f"{owner} sockets")


def _validate_lifespan(
    lifespan: DeclaredLifespan | None, *, feature_name: str
) -> DeclaredLifespan | None:
    raw_lifespan: object = lifespan
    if raw_lifespan is not None and not callable(raw_lifespan):
        msg = f"feature {feature_name!r} lifespan must be callable or None"
        raise FeatureConfigurationError(msg)
    if lifespan is not None:
        lifespan_injection(lifespan, feature_name=feature_name)
    return lifespan


def _normalize_checks(checks: Sequence[FeatureCheck]) -> tuple[FeatureCheck, ...]:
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
    return normalized_checks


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


def extend_overrides(
    existing: Sequence[Provider | Callable[[], Provider]],
    providers: Sequence[Provider | Callable[[], Provider]],
) -> tuple[Provider | Callable[[], Provider], ...]:
    if not providers:
        raise FeatureConfigurationError("override expects at least one provider")
    return unique_provider_sources(
        (*existing, *providers), owner="Composition overrides"
    )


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
