from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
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
from fastapi_canon.integration import FeatureParts, Integration

from .background import Background
from .errors import (
    ErrorHandler,
    declared_errors,
    error_handlers,
    feature_error_registry,
)
from .lifespans import DeclaredLifespan, lifespan_injection
from .sockets import mounted_router, websocket_type

if TYPE_CHECKING:
    from fastapi_canon.websockets import WebSocket


@dataclass(frozen=True, slots=True, init=False)
class Feature:
    name: str
    routers: tuple[APIRouter | WebSocket, ...]
    all_routers: tuple[APIRouter, ...] = field(init=False, repr=False, compare=False)
    background: tuple[Background, ...]
    providers: tuple[Provider | Callable[[], Provider], ...]
    integrations: FeatureParts
    errors: tuple[AnyError | ErrorHandler, ...]
    exception_handlers: Mapping[type[Exception], ExceptionHandler] = field(
        init=False, repr=False, compare=False
    )
    lifespan: DeclaredLifespan | None
    checks: tuple[FeatureCheck, ...]

    def __init__(
        self,
        *,
        name: str,
        routers: Sequence[APIRouter | WebSocket] = (),
        background: Sequence[Background] = (),
        providers: Sequence[Provider | Callable[[], Provider]] = (),
        integrations: FeatureParts | None = None,
        errors: Sequence[AnyError | ErrorHandler] = (),
        lifespan: DeclaredLifespan | None = None,
        checks: Sequence[FeatureCheck] = (),
    ) -> None:
        object.__setattr__(self, "checks", _normalize_checks(checks))
        feature_name = _validate_feature_name(name)
        owner = f"feature {feature_name!r}"
        declared_routers = _declared_routers(routers, owner=owner)
        all_routers = tuple(map(mounted_router, declared_routers))
        declared = declared_errors(errors, owner=owner)
        object.__setattr__(self, "name", feature_name)
        object.__setattr__(self, "routers", declared_routers)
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
        object.__setattr__(
            self, "integrations", _feature_integrations(integrations, owner=owner)
        )
        object.__setattr__(
            self, "exception_handlers", error_handlers(declared, owner=owner)
        )
        object.__setattr__(self, "errors", declared)
        object.__setattr__(
            self, "lifespan", _validate_lifespan(lifespan, feature_name=feature_name)
        )
        feature_error_registry(feature_name, all_routers, declared)

    @property
    def error_registry(self) -> ErrorRegistry | None:
        return feature_error_registry(self.name, self.all_routers, self.errors)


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
    feature: Feature, *, selected: bool, enabled: set[type[Integration]]
) -> Feature:
    if selected:
        parts = tuple(
            part for part in feature.integrations.parts if part.integration in enabled
        )
        if parts == feature.integrations.parts:
            return feature
        return replace(feature, integrations=FeatureParts(parts))
    registry = feature.error_registry
    handlers = tuple(
        error for error in feature.errors if isinstance(error, ErrorHandler)
    )
    return Feature(
        name=feature.name,
        providers=feature.providers,
        errors=(*(tuple(registry) if registry is not None else ()), *handlers),
    )


def _feature_integrations(value: object, *, owner: str) -> FeatureParts:
    if value is None:
        return FeatureParts()
    if not isinstance(value, FeatureParts):
        raise FeatureConfigurationError(
            f"{owner} integrations must be FeatureIntegrations"
        )
    return value


def _declared_routers(
    values: Sequence[APIRouter | WebSocket], *, owner: str
) -> tuple[APIRouter | WebSocket, ...]:
    parameter = f"{owner} routers"
    if all(isinstance(value, APIRouter) for value in values):
        return unique_instances(values, APIRouter, parameter)
    accepted = (APIRouter, websocket_type())
    declared: list[APIRouter | WebSocket] = []
    for index, value in enumerate(values):
        if not isinstance(value, accepted):
            msg = f"{parameter}[{index}] must be an APIRouter or WebSocket instance"
            raise FeatureConfigurationError(msg)
        declared.append(value)
    unique_instances(declared, object, parameter)
    return tuple(declared)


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
