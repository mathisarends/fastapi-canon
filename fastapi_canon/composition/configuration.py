from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain

from dishka import AsyncContainer, Provider
from fastapi import APIRouter
from starlette.middleware import Middleware

from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integrations.base import (
    Integration,
    IntegrationError,
    McpIntegration,
)
from fastapi_canon.references import FieldRef
from fastapi_canon.routing import (
    Gate,
    GateResult,
    GateStep,
    Requirements,
    declares_mcp,
    gate_steps,
    public,
)
from fastapi_canon.routing.application_gate import ApplicationGate
from fastapi_canon.service import Service

from .background import (
    Background,
    BackgroundRun,
    GraceSeconds,
)
from .environment import read_setting
from .feature import (
    ErrorOptions,
    Feature,
    feature_for_worker,
    unique_provider_sources,
)
from .inputs import WebSocket
from .routers import prefixed_router, validate_root_router
from .settings import (
    SharedWebSocket,
    configured_logging,
    find_integration,
    sequence_items,
    unique_instances,
)

type OverrideSource = Provider | Callable[[], Provider] | GateResult


@dataclass(frozen=True, slots=True, kw_only=True)
class Derivation:
    overrides: tuple[OverrideSource, ...] = ()
    declared: CompositionConfig | None = field(default=None, repr=False, compare=False)
    worker: bool = False
    selected: frozenset[str] | None = None


@dataclass(frozen=True, slots=True, init=False)
class CompositionConfig:
    name: str | None
    version: str | None
    environment: str | None
    service: Service | None = field(init=False, repr=False, compare=False)
    features: tuple[Feature, ...]
    errors: ErrorOptions
    router_factory: Callable[[], APIRouter] | None
    websocket: WebSocket | None
    shared_websocket: SharedWebSocket | None = field(
        init=False, repr=False, compare=False
    )
    integrations: tuple[Integration, ...]
    middleware: tuple[Middleware, ...]
    background: tuple[Background, ...]
    grace_seconds: GraceSeconds
    requires: Requirements
    _derivation: Derivation

    @property
    def overrides(self) -> tuple[OverrideSource, ...]:
        return self._derivation.overrides

    @property
    def declared(self) -> CompositionConfig | None:
        return self._derivation.declared

    @property
    def selected(self) -> frozenset[str] | None:
        return self._derivation.selected

    @property
    def is_worker(self) -> bool:
        return self._derivation.worker

    @property
    def default_steps(self) -> tuple[GateStep, ...]:
        return gate_steps(self.requires)

    @property
    def contract_source(self) -> CompositionConfig:
        if self.is_worker and self.declared is not None:
            return self.declared
        return self


def application_gate(requires: Requirements) -> ApplicationGate:
    if requires is public:
        raise FeatureConfigurationError(
            "Application(requires=public) has no effect. Leave requires= out."
        )
    try:
        return ApplicationGate(requires)
    except ConfigurationError as error:
        raise FeatureConfigurationError(f"Application requires: {error}") from error


def composition_routers(composition: CompositionConfig) -> tuple[APIRouter, ...]:
    return tuple(router for _, router in owned_routers(composition))


def owned_routers(
    composition: CompositionConfig,
) -> tuple[tuple[Feature, APIRouter], ...]:
    owned: list[tuple[Feature, APIRouter]] = []
    for feature in composition.features:
        owned.extend((feature, router) for router in feature.routers)
    shared = composition.shared_websocket
    if shared is not None:
        host = shared.features[0]
        owned.extend(
            (feature, shared.router)
            for feature in composition.features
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
    for source in sources:
        raw_source: object = source
        if isinstance(raw_source, Gate):
            raise FeatureConfigurationError(
                f"Application overrides contain gate {raw_source.name!r} without a "
                f"result. Pass {raw_source.name}.returning(value) instead."
            )
    return unique_provider_sources((*existing, *sources), owner="Application overrides")


def gate_results(overrides: Sequence[OverrideSource]) -> tuple[GateResult, ...]:
    return tuple(source for source in overrides if isinstance(source, GateResult))


def provider_overrides(
    overrides: Sequence[OverrideSource],
) -> tuple[Provider | Callable[[], Provider], ...]:
    return tuple(source for source in overrides if not isinstance(source, GateResult))


def background_run(
    composition: CompositionConfig, *, background: bool = True
) -> BackgroundRun:
    raw_background: object = background
    if not isinstance(raw_background, bool):
        raise FeatureConfigurationError("background must be a bool")
    return BackgroundRun(
        composition.background if background else (),
        composition.grace_seconds,
    )


def declared_background(
    background: Sequence[Background],
) -> tuple[Background, ...]:
    groups = sequence_items(background, "background", kind="Background")
    return unique_instances(groups, Background, "background")


def without_routes[CompositionT: CompositionConfig](
    composition: CompositionT,
) -> CompositionT:
    derivation = replace(
        composition._derivation,
        declared=composition,
        worker=True,
    )
    return replace(
        composition,
        features=tuple(map(feature_for_worker, composition.features)),
        websocket=None,
        _derivation=derivation,
    )


def early_logging(composition: CompositionConfig) -> AbstractContextManager[None]:
    if referenced_settings(composition):
        return nullcontext()
    return logging_context(composition)


def logging_context(
    composition: CompositionConfig, container: AsyncContainer | None = None
) -> AbstractContextManager[None]:
    config = configured_logging(integrations_with_settings(composition, container))
    service = composition.service
    if config is None or service is None:
        return nullcontext()
    return config.activate(service)


def integrations_with_settings(
    composition: CompositionConfig, container: AsyncContainer | None
) -> tuple[Integration, ...]:
    read = partial(read_setting, container)
    return tuple(
        integration.with_settings(read) for integration in composition.integrations
    )


def referenced_settings(composition: CompositionConfig) -> tuple[FieldRef, ...]:
    return tuple(
        chain.from_iterable(
            integration.referenced_settings for integration in composition.integrations
        )
    )


def composition_service(
    integrations: Sequence[Integration],
    *,
    name: str | None,
    version: str | None,
    environment: str | None,
) -> Service | None:
    if name is not None:
        return Service(name=name, version=version, environment=environment)
    if version is not None or environment is not None:
        raise FeatureConfigurationError(
            "Application requires name when version or environment is set"
        )
    if configured_logging(integrations) is not None:
        raise FeatureConfigurationError(
            "Application requires name when logging is enabled"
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


def require_enabled_integrations(composition: CompositionConfig) -> None:
    enabled = {type(item) for item in composition.integrations}
    for feature in composition.features:
        for part in feature.all_integrations:
            kind = part.integration
            if kind in enabled:
                continue
            raise IntegrationError(
                "canon.integrations.E001",
                f"Feature {feature.name!r} declares {type(part).__name__}, but "
                "the composition does not enable its integration",
                f"Add {kind.__name__}(...) to integrations.",
            )
    if (
        composition.declared is not None
        or find_integration(composition.integrations, McpIntegration) is not None
    ):
        return
    for feature in composition.features:
        if declares_mcp(feature.routers):
            raise IntegrationError(
                "canon.integrations.E001",
                f"Feature {feature.name!r} declares MCP operations on a router, "
                "but the composition does not enable its integration",
                "Add Mcp() to integrations.",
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
    validate_root_router(wrapper)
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
    if not _is_prefix(prefix):
        raise FeatureConfigurationError(
            "prefix must be empty or start with '/' without a trailing '/'"
        )
    if prefix:
        if router_factory is not None:
            raise FeatureConfigurationError("Use either prefix or router_factory")
        return prefixed_router(prefix)
    return router_factory


def _is_prefix(value: object) -> bool:
    if not isinstance(value, str):
        return False
    return not value or (value.startswith("/") and not value.endswith("/"))
