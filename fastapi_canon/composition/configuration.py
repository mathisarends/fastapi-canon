from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field

from dishka import Provider
from fastapi import APIRouter
from starlette.middleware import Middleware

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    DatabaseIntegration,
    Integration,
    IntegrationError,
    McpIntegration,
    TelemetryIntegration,
    WebRtcIntegration,
    WebSocketSettings,
    integration_kind,
)
from fastapi_canon.logging import Logging
from fastapi_canon.routing import Gate, GateResult, declares_mcp
from fastapi_canon.service import Service, as_service

from .background import Background, BackgroundPlan
from .bundle import Bundle
from .feature import ErrorOptions, Feature, unique_provider_sources
from .routers import has_operations, prefixed_router
from .settings import (
    SharedWebSocket,
    contribution_name,
    enabled_kinds,
    missing_integration_hint,
)

type OverrideSource = Provider | Callable[[], Provider] | GateResult


@dataclass(frozen=True, slots=True, init=False)
class CompositionConfig:
    bundles: tuple[Bundle, ...]
    features: tuple[Feature, ...]
    all_features: tuple[Feature, ...] = field(init=False, repr=False)
    errors: ErrorOptions
    router_factory: Callable[[], APIRouter] | None
    websocket: WebSocketSettings | None
    shared_websocket: SharedWebSocket | None = field(
        init=False, repr=False, compare=False
    )
    database: DatabaseIntegration | None
    telemetry: TelemetryIntegration | None
    mcp: McpIntegration | None
    webrtc: WebRtcIntegration | None
    integrations: tuple[Integration, ...]
    all_integrations: tuple[Integration, ...] = field(init=False, repr=False)
    service: Service | None
    logging: Logging | None
    request_logging: bool
    overrides: tuple[OverrideSource, ...]
    middleware: tuple[Middleware, ...]
    outer_middleware: tuple[Middleware, ...]
    declared: CompositionConfig | None = field(init=False, repr=False, compare=False)


def composition_routers(composition: CompositionConfig) -> tuple[APIRouter, ...]:
    return tuple(router for _, router in owned_routers(composition))


def owned_routers(
    composition: CompositionConfig,
) -> tuple[tuple[Feature, APIRouter], ...]:
    owned: list[tuple[Feature, APIRouter]] = []
    for feature in composition.all_features:
        owned.extend((feature, router) for router in feature.all_routers)
    shared = composition.shared_websocket
    if shared is not None:
        host = shared.features[0]
        owned.extend(
            (feature, shared.router)
            for feature in composition.all_features
            if feature.name == host
        )
    return tuple(owned)


def extend_overrides(
    existing: Sequence[OverrideSource], sources: Sequence[OverrideSource]
) -> tuple[OverrideSource, ...]:
    if not sources:
        raise FeatureConfigurationError(
            "override expects at least one provider or gate result"
        )
    return unique_overrides((*existing, *sources))


def unique_overrides(sources: Sequence[OverrideSource]) -> tuple[OverrideSource, ...]:
    for source in sources:
        raw_source: object = source
        if isinstance(raw_source, Gate):
            raise FeatureConfigurationError(
                f"Composition overrides contain gate {raw_source.name!r} without a "
                f"result. Pass {raw_source.name}.returning(value) instead."
            )
    return unique_provider_sources(sources, owner="Composition overrides")


def gate_results(overrides: Sequence[OverrideSource]) -> tuple[GateResult, ...]:
    return tuple(source for source in overrides if isinstance(source, GateResult))


def provider_overrides(
    overrides: Sequence[OverrideSource],
) -> tuple[Provider | Callable[[], Provider], ...]:
    return tuple(source for source in overrides if not isinstance(source, GateResult))


def background_plan(composition: CompositionConfig) -> BackgroundPlan:
    groups: list[Background] = []
    for feature in composition.all_features:
        groups.extend(feature.background)
    return BackgroundPlan(groups)


def logging_context(
    config: Logging | None, service: Service | None
) -> AbstractContextManager[None]:
    if config is None or service is None:
        return nullcontext()
    from fastapi_canon.logging import activate_logging

    return activate_logging(config, service=service)


def composition_service(
    value: Service | str | None, logging: Logging | None
) -> Service | None:
    if logging is not None and not isinstance(logging, Logging):
        raise FeatureConfigurationError("logging must be Logging or None")
    if value is not None:
        return as_service(value)
    if logging is not None:
        raise FeatureConfigurationError(
            "Composition requires service when logging is enabled"
        )
    return None


def error_options(value: ErrorOptions | None) -> ErrorOptions:
    raw_value: object = value
    if raw_value is None:
        return ErrorOptions()
    if not isinstance(raw_value, ErrorOptions):
        msg = "errors must be an ErrorOptions instance or None"
        raise FeatureConfigurationError(msg)
    return raw_value


def requested_integrations(
    features: Sequence[Feature],
) -> tuple[type[Integration], ...]:
    requested: list[type[Integration]] = []
    for feature in features:
        requested.extend(part.integration for part in feature.all_integrations)
    return tuple(requested)


def require_enabled_integrations(composition: CompositionConfig) -> None:
    enabled = enabled_kinds(composition.all_integrations)
    for feature in composition.all_features:
        for part in feature.all_integrations:
            kind = part.integration
            if integration_kind(kind) in enabled:
                continue
            raise IntegrationError(
                "canon.integrations.E001",
                f"Feature {feature.name!r} declares {contribution_name(part)}, but "
                "the composition does not enable its integration",
                missing_integration_hint(kind),
            )
    if composition.mcp is not None or composition.declared is not None:
        return
    for feature in composition.all_features:
        if declares_mcp(feature.all_routers):
            raise IntegrationError(
                "canon.integrations.E001",
                f"Feature {feature.name!r} declares MCP operations on a router, "
                "but the composition does not enable its integration",
                missing_integration_hint(McpIntegration),
            )


def prepare_routers(
    routers: tuple[APIRouter, ...],
    router_factory: Callable[[], APIRouter] | None,
    validate_paths: Callable[[str], None],
) -> tuple[APIRouter, ...]:
    if router_factory is None:
        validate_paths("")
        return routers
    try:
        wrapper: object = router_factory()
    except Exception as error:
        msg = "router_factory failed"
        raise FeatureConfigurationError(msg) from error
    if not isinstance(wrapper, APIRouter):
        msg = f"router_factory returned {type(wrapper).__name__}, expected APIRouter"
        raise FeatureConfigurationError(msg)
    if has_operations(wrapper):
        msg = (
            "router_factory must return a fresh APIRouter without routes or "
            "operations. Declare them on a feature router."
        )
        raise FeatureConfigurationError(msg)
    validate_paths(wrapper.prefix)
    try:
        for router in routers:
            wrapper.include_router(router)
    except Exception as error:
        msg = f"composition router failed to include feature routers: {error}"
        raise FeatureConfigurationError(msg) from error
    return (wrapper,)


def root_factory(
    *, prefix: str = "", router_factory: Callable[[], APIRouter] | None = None
) -> Callable[[], APIRouter] | None:
    raw_router_factory: object = router_factory
    if raw_router_factory is not None and not callable(raw_router_factory):
        msg = "router_factory must be callable or None"
        raise FeatureConfigurationError(msg)
    if (
        not isinstance(prefix, str)
        or (prefix and not prefix.startswith("/"))
        or prefix.endswith("/")
    ):
        raise FeatureConfigurationError(
            "prefix must be empty or start with '/' without a trailing '/'"
        )
    if prefix:
        if router_factory is not None:
            raise FeatureConfigurationError("Use either prefix or router_factory")
        return prefixed_router(prefix)
    return router_factory
