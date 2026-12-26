from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from inspect import iscoroutinefunction

from dishka import (
    Provider,
)
from fastapi import APIRouter
from starlette.types import ExceptionHandler

from fastapi_canon.diagnostics import (
    FeatureCheck,
)
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError
from fastapi_canon.integration import (
    DatabaseIntegration,
    Integration,
    IntegrationPart,
    McpIntegration,
    SqlTable,
    TelemetryIntegration,
    WebRTCIntegration,
    integration_kind,
)

from .background import Background
from .errors import (
    declared_errors,
    exception_handler_map,
    feature_error_registry,
    with_feature_errors,
)
from .inputs import Instrumentation, McpMount, WebSocket
from .lifespans import DeclaredLifespan, lifespan_injection
from .routers import prepare_connections, router_sessions, shared_socket
from .settings import (
    SharedWebSocket,
    feature_contributions,
    sequence_items,
    single_line_name,
)


@dataclass(frozen=True, slots=True, init=False)
class Feature:
    name: str
    routers: tuple[APIRouter, ...]
    jobs: tuple[Background, ...]
    providers: tuple[Provider | Callable[[], Provider], ...]
    tables: tuple[type | SqlTable, ...]
    instrumentation: tuple[type | Instrumentation, ...]
    mcp_mounts: tuple[McpMount, ...]
    integrations: tuple[IntegrationPart, ...]
    _include_webrtc: bool = field(init=False, repr=False, compare=False)
    _builtin_parts: tuple[IntegrationPart, ...] = field(
        init=False, repr=False, compare=False
    )
    raises: tuple[AnyError, ...]
    exception_handlers: Mapping[type[Exception], ExceptionHandler]
    lifespan: DeclaredLifespan | None
    checks: tuple[FeatureCheck, ...]

    # smelt: ignore-next[complexity/excess-constructor-parameters] -- expose typed feature contributions as named options
    def __init__(
        self,
        *,
        name: str,
        routers: Sequence[APIRouter] = (),
        jobs: Sequence[Background] = (),
        providers: Sequence[Provider | Callable[[], Provider]] = (),
        raises: Sequence[AnyError] = (),
        exception_handlers: Mapping[type[Exception], ExceptionHandler] | None = None,
        lifespan: DeclaredLifespan | None = None,
        checks: Sequence[FeatureCheck] = (),
        tables: Sequence[type | SqlTable] = (),
        instrumentation: Sequence[type | Instrumentation] = (),
        mcp_mounts: Sequence[McpMount] = (),
        integrations: Sequence[IntegrationPart] = (),
    ) -> None:
        object.__setattr__(self, "checks", _normalize_checks(checks))
        feature_name = single_line_name(name, "feature")
        owner = f"feature {feature_name!r}"
        declared_routers = unique_instances(routers, APIRouter, f"{owner} routers")
        prepare_connections(declared_routers)
        object.__setattr__(self, "_include_webrtc", True)
        declared = declared_errors(raises, owner=owner)
        object.__setattr__(self, "name", feature_name)
        object.__setattr__(self, "routers", declared_routers)
        job_groups = sequence_items(jobs, f"{owner} jobs", kind="Background")
        object.__setattr__(
            self, "jobs", unique_instances(job_groups, Background, f"{owner} jobs")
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
            mcp_mounts=mcp_mounts,
            integrations=integrations,
        )
        for item in fields(contributions):
            object.__setattr__(self, item.name, getattr(contributions, item.name))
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
        return (*self._builtin_parts, *sessions, *self.integrations)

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
        kinds = {
            integration_kind(part.integration) for part in feature.all_integrations
        }
        if kinds <= enabled:
            return feature
        integrations = tuple(
            part for part in feature.integrations if part.integration in enabled
        )
        projected = replace(
            feature,
            tables=feature.tables if DatabaseIntegration in enabled else (),
            instrumentation=(
                feature.instrumentation if TelemetryIntegration in enabled else ()
            ),
            mcp_mounts=feature.mcp_mounts if McpIntegration in enabled else (),
            integrations=integrations,
        )
        if WebRTCIntegration not in enabled:
            object.__setattr__(projected, "_include_webrtc", False)
        return projected
    registry = feature.error_registry
    return Feature(
        name=feature.name,
        providers=feature.providers,
        raises=tuple(registry) if registry is not None else (),
        exception_handlers=feature.exception_handlers,
    )


def feature_for_worker(feature: Feature, groups: Sequence[Background]) -> Feature:
    return replace(
        feature,
        routers=(),
        jobs=tuple(group for group in feature.jobs if group in groups),
        mcp_mounts=(),
        checks=(),
    )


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
