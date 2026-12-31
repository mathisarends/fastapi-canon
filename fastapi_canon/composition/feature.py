from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from dishka import Provider
from fastapi import APIRouter
from starlette.types import ExceptionHandler

from fastapi_canon.error import ErrorDeclaration
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError
from fastapi_canon.integrations.base import (
    Integration,
    IntegrationPart,
    McpIntegration,
)

from .errors import (
    declared_errors,
    exception_handler_map,
    feature_error_registry,
    with_feature_errors,
)
from .inputs import WebSocket
from .lifespans import DeclaredLifespan, lifespan_injection
from .operations import APPLICATION
from .routers import prepare_connections, router_sessions, shared_socket
from .settings import (
    SharedWebSocket,
    feature_parts,
    single_line_name,
    unique_instances,
)


@dataclass(frozen=True, slots=True, init=False)
class Feature:
    name: str
    routers: tuple[APIRouter, ...]
    providers: tuple[Provider | Callable[[], Provider], ...]
    integrations: tuple[IntegrationPart, ...]
    _include_webrtc: bool = field(init=False, repr=False, compare=False)
    raises: tuple[AnyError, ...]
    exception_handlers: Mapping[type[Exception], ExceptionHandler]
    lifespan: DeclaredLifespan | None

    def __init__(
        self,
        *,
        name: str,
        routers: Sequence[APIRouter] = (),
        providers: Sequence[Provider | Callable[[], Provider]] = (),
        raises: Sequence[ErrorDeclaration] = (),
        exception_handlers: Mapping[type[Exception], ExceptionHandler] | None = None,
        lifespan: DeclaredLifespan | None = None,
        integrations: Sequence[IntegrationPart] = (),
    ) -> None:
        feature_name = _feature_name(name)
        owner = f"feature {feature_name!r}"
        declared_routers = unique_instances(routers, APIRouter, f"{owner} routers")
        prepare_connections(declared_routers)
        object.__setattr__(self, "_include_webrtc", True)
        declared = declared_errors(raises, owner=owner)
        object.__setattr__(self, "name", feature_name)
        object.__setattr__(self, "routers", declared_routers)
        object.__setattr__(
            self,
            "providers",
            unique_provider_sources(providers, owner=f"{owner} providers"),
        )
        object.__setattr__(self, "integrations", feature_parts(integrations, owner))
        object.__setattr__(
            self,
            "exception_handlers",
            exception_handler_map(exception_handlers, owner=owner),
        )
        object.__setattr__(self, "raises", declared)
        object.__setattr__(
            self, "lifespan", _validate_lifespan(lifespan, feature_name=feature_name)
        )
        feature_error_registry(
            feature_name, declared_routers, declared, parts=self.all_integrations
        )

    @property
    def all_integrations(self) -> tuple[IntegrationPart, ...]:
        sessions = router_sessions(self.routers) if self._include_webrtc else ()
        return (*self.integrations, *sessions)

    @property
    def error_registry(self) -> ErrorRegistry | None:
        return feature_error_registry(
            self.name, self.routers, self.raises, parts=self.all_integrations
        )


@dataclass(frozen=True, slots=True, init=False)
class ErrorOptions:
    type_base: str | None
    catalog_name: str | None
    include_validation_errors: bool
    include_http_exceptions: bool
    include_unhandled_errors: bool

    def __init__(
        self,
        *,
        type_base: str | None = None,
        catalog_name: str | None = "application",
        include_validation_errors: bool = True,
        include_http_exceptions: bool = True,
        include_unhandled_errors: bool = True,
    ) -> None:
        try:
            validated = ErrorRegistry(errors=[], type_base=type_base, name=catalog_name)
        except ErrorConfigurationError as error:
            raise FeatureConfigurationError(str(error)) from error
        validate_bool(include_validation_errors, "include_validation_errors")
        validate_bool(include_http_exceptions, "include_http_exceptions")
        validate_bool(include_unhandled_errors, "include_unhandled_errors")
        object.__setattr__(self, "type_base", validated.type_base)
        object.__setattr__(self, "catalog_name", validated.name)
        object.__setattr__(
            self,
            "include_validation_errors",
            include_validation_errors,
        )
        object.__setattr__(self, "include_http_exceptions", include_http_exceptions)
        object.__setattr__(self, "include_unhandled_errors", include_unhandled_errors)


def shared_connection(
    features: Sequence[Feature], websocket: WebSocket | None
) -> SharedWebSocket | None:
    routers = [(feature.name, feature.routers) for feature in features]
    return shared_socket(routers, websocket)


def routers_with_feature_errors(
    owned: Sequence[tuple[Feature, APIRouter]],
) -> tuple[APIRouter, ...]:
    return tuple(
        with_feature_errors(router, feature.raises) for feature, router in owned
    )


def feature_for_test(
    feature: Feature, *, selected: bool, enabled: frozenset[type[Integration]]
) -> Feature:
    if selected:
        if all(part.integration in enabled for part in feature.all_integrations):
            return feature
        contributions = tuple(
            part for part in feature.integrations if part.integration in enabled
        )
        projected = replace(feature, integrations=contributions)
        sessions = router_sessions(feature.routers)
        if not feature._include_webrtc or any(
            part.integration not in enabled for part in sessions
        ):
            object.__setattr__(projected, "_include_webrtc", False)
        return projected
    registry = feature.error_registry
    return Feature(
        name=feature.name,
        providers=feature.providers,
        raises=tuple(registry) if registry is not None else (),
        exception_handlers=feature.exception_handlers,
    )


def feature_for_worker(feature: Feature) -> Feature:
    contributions = tuple(
        part
        for part in feature.integrations
        if not issubclass(part.integration, McpIntegration)
    )
    return replace(feature, routers=(), integrations=contributions)


def declared_features(features: Sequence[Feature]) -> tuple[Feature, ...]:
    declared = unique_instances(features, Feature, "features")
    _validate_unique_names(declared)
    return declared


def _validate_unique_names(features: tuple[Feature, ...]) -> None:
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


def _feature_name(name: object) -> str:
    feature_name = single_line_name(name, "feature")
    if feature_name == APPLICATION:
        raise FeatureConfigurationError(
            f"feature name {APPLICATION!r} is reserved for routes added on the app; "
            "choose another name"
        )
    return feature_name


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


def unique_provider_sources[SourceT](
    values: Sequence[SourceT], *, owner: str
) -> tuple[SourceT, ...]:
    result: list[SourceT] = []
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
