from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain

from dishka import Provider
from fastapi import APIRouter

from fastapi_canon.error import ErrorDeclaration
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError
from fastapi_canon.integrations.base import (
    Integration,
    IntegrationPart,
    McpIntegration,
)
from fastapi_canon.routing import GateStep
from fastapi_canon.routing.application_gate import ApplicationGate

from .errors import (
    declared_errors,
    feature_error_registry,
    with_feature_errors,
)
from .inputs import WebSocket
from .lifespans import DeclaredLifespan, FeatureLifespan
from .operations import APPLICATION
from .routers import prepare_connections, router_sessions, shared_socket
from .settings import (
    SharedWebSocket,
    feature_parts,
    sequence_items,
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
    _declared: Feature | None = field(init=False, repr=False, compare=False)
    raises: tuple[AnyError, ...]
    lifespan: DeclaredLifespan | tuple[DeclaredLifespan, ...] | None

    def __init__(
        self,
        *,
        name: str,
        routers: Sequence[APIRouter] = (),
        providers: Sequence[Provider | Callable[[], Provider]] = (),
        raises: Sequence[ErrorDeclaration] = (),
        lifespan: DeclaredLifespan | Sequence[DeclaredLifespan] | None = None,
        integrations: Sequence[IntegrationPart] = (),
    ) -> None:
        feature_name = _feature_name(name)
        owner = f"feature {feature_name!r}"
        declared_routers = unique_instances(routers, APIRouter, f"{owner} routers")
        prepare_connections(declared_routers)
        object.__setattr__(self, "_include_webrtc", True)
        object.__setattr__(self, "_declared", None)
        declared = declared_errors(raises, owner=owner)
        object.__setattr__(self, "name", feature_name)
        object.__setattr__(self, "routers", declared_routers)
        object.__setattr__(
            self,
            "providers",
            unique_provider_sources(providers, owner=f"{owner} providers"),
        )
        object.__setattr__(self, "integrations", feature_parts(integrations, owner))
        object.__setattr__(self, "raises", declared)
        hooks = _lifespans(lifespan, feature_name)
        if lifespan is not None and not callable(lifespan):
            lifespan = tuple(hook.target for hook in hooks)
        object.__setattr__(self, "lifespan", lifespan)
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
    features: Sequence[Feature],
    websocket: WebSocket | None,
    default: tuple[GateStep, ...] = (),
) -> SharedWebSocket | None:
    routers = [(feature.name, feature.routers) for feature in features]
    return shared_socket(routers, websocket, default)


def protected_features(
    features: Sequence[Feature], gate: ApplicationGate
) -> tuple[Feature, ...]:
    return tuple(_protected(feature, gate) for feature in features)


def declared_feature(feature: Feature) -> Feature:
    return feature if feature._declared is None else feature._declared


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


def feature_lifespans(features: Sequence[Feature]) -> tuple[FeatureLifespan, ...]:
    groups = (_lifespans(feature.lifespan, feature.name) for feature in features)
    return tuple(chain.from_iterable(groups))


def _protected(feature: Feature, gate: ApplicationGate) -> Feature:
    routers = tuple(map(gate.protect, feature.routers))
    if all(new is old for new, old in zip(routers, feature.routers, strict=True)):
        return feature
    protected = replace(feature, routers=routers)
    object.__setattr__(protected, "_include_webrtc", feature._include_webrtc)
    object.__setattr__(protected, "_declared", declared_feature(feature))
    return protected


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


def _lifespans(
    lifespan: DeclaredLifespan | Sequence[DeclaredLifespan] | None, feature_name: str
) -> tuple[FeatureLifespan, ...]:
    if lifespan is None:
        return ()
    owner = f"feature {feature_name!r} lifespan"
    hooks = (lifespan,) if callable(lifespan) else sequence_items(lifespan, owner)
    declared = []
    for index, hook in enumerate(hooks):
        raw: object = hook
        if not callable(raw):
            raise FeatureConfigurationError(f"{owner}[{index}] must be callable")
        position = index if len(hooks) > 1 else None
        declared.append(FeatureLifespan.declared(feature_name, hook, position))
    return tuple(declared)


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
