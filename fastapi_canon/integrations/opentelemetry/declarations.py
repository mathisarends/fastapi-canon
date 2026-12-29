from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from functools import partial
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Protocol,
    Self,
    runtime_checkable,
)

from dishka import FromComponent, Provider, Scope
from starlette.types import Scope as ASGIScope

from fastapi_canon.errors import FeatureConfigurationError, MissingDependencyError
from fastapi_canon.integration import (
    DeclaredPort,
    ErrorLookup,
    Installer,
    IntegrationContext,
    JobTracing,
    McpTracing,
    Parts,
    ProviderContext,
    TelemetryIntegration,
    TelemetryPart,
)
from fastapi_canon.service import Service

from .export import configured_sdk
from .factories import takes_service
from .listing import undeclared_ports
from .operations import operation_spans
from .sdk import SdkFactory, SdkProviders

if TYPE_CHECKING:
    from fastapi_canon.websockets import ConnectionScope, Middleware, RequestScope


@runtime_checkable
class ResourceInstrumentation(Protocol):
    """Instrument every Dishka-provided resource of an accepted type.

    Register a zero-argument factory in the ``fastapi_canon.telemetry_resources``
    entry-point group to enable it by default. ``instrument`` returns a context
    that stays open for the resource's Dishka lifetime; it must not instrument
    a resource that already has instrumentation.
    """

    def accepts(self, provided: type[Any]) -> bool:
        """Return whether a provided type should be instrumented."""
        ...

    def instrument(
        self, resource: Any, telemetry: Telemetry
    ) -> AbstractContextManager[object]:
        """Return the context that instruments *resource* while it is open."""
        ...


@dataclass(frozen=True, slots=True, init=False)
class Instrumentation(TelemetryPart):
    port: type[Any]
    expected: tuple[type[Exception], ...]
    component: str

    def __init__(
        self,
        port: type[Any],
        *,
        expected: Sequence[type[Exception]] = (),
        component: str = "",
    ) -> None:
        _validate_port(port)
        failures = _expected_exceptions(expected)
        if not isinstance(component, str):
            raise FeatureConfigurationError("component must be a string")
        object.__setattr__(self, "port", port)
        object.__setattr__(self, "expected", failures)
        object.__setattr__(self, "component", component)


def _validate_port(port: object) -> None:
    if not isinstance(port, type):
        raise FeatureConfigurationError("Instrumentation port must be a class")
    if not instrumented_methods(port):
        raise FeatureConfigurationError(
            f"{port.__name__}: Instrumentation requires public async methods or "
            "async __call__"
        )


def _expected_exceptions(
    expected: Sequence[type[Exception]],
) -> tuple[type[Exception], ...]:
    failures = tuple(expected)
    if any(
        not isinstance(cls, type) or not issubclass(cls, Exception) for cls in failures
    ):
        raise FeatureConfigurationError("expected must contain Exception subclasses")
    return failures


def _require_bool(name: str, value: object) -> None:
    if not isinstance(value, bool):
        raise FeatureConfigurationError(f"{name} must be a bool")


@dataclass(frozen=True, slots=True, kw_only=True)
class OperationSpans:
    fastapi: bool = True
    jobs: bool = True
    mcp: bool = True

    def __post_init__(self) -> None:
        _require_bool("OperationSpans.fastapi", self.fastapi)
        _require_bool("OperationSpans.jobs", self.jobs)
        _require_bool("OperationSpans.mcp", self.mcp)


@dataclass(frozen=True, slots=True, kw_only=True)
class Telemetry(TelemetryIntegration):
    exclude: Callable[[ASGIScope], bool] | None = None
    operation_spans: bool | OperationSpans = True
    port_spans: bool = True
    port_metrics: bool = False
    problem_details: bool = True
    tracing: bool = True
    metrics: bool = True
    logs: bool = False
    resources: Sequence[ResourceInstrumentation] | None = None
    shutdown: Callable[[], None] | None = None
    sdk: SdkProviders | SdkFactory | None = None

    def __post_init__(self) -> None:
        self._validate_options()
        if self.shutdown is None:
            sdk = configured_sdk(
                self.sdk,
                tracing=self.tracing,
                metrics=self.metrics or self.port_metrics,
                logs=self.logs,
            )
            object.__setattr__(self, "sdk", sdk)
        object.__setattr__(self, "resources", _resources(self.resources))

    @classmethod
    def disabled(cls) -> Self:
        return cls(tracing=False, metrics=False, logs=False, port_spans=False)

    def provider(
        self, *, component: str = "", service: Service | None = None
    ) -> Provider:

        provider = Provider(component=component)
        if component == "" and self.tracing:
            spans = resolve_spans(self)
            if spans.jobs:
                provider.provide(_job_tracing, scope=Scope.APP)
            if spans.mcp:
                provider.provide(_mcp_tracing, scope=Scope.APP)
        if not callable(self.sdk):
            provider.provide(lambda: self, provides=Telemetry, scope=Scope.APP)
            return provider
        if component == "":
            provider.provide(
                _sdk_resource(_opener(self.sdk, service)),
                provides=SdkProviders,
                scope=Scope.APP,
            )
        provider.provide(_owned(self), provides=Telemetry, scope=Scope.APP)
        return provider

    def websocket_middleware(
        self,
        *,
        connection_spans: bool = False,
        propagate_baggage: bool = False,
        record_exceptions: bool = False,
        exclude: Callable[[ConnectionScope | RequestScope], bool] | None = None,
    ) -> Middleware:
        providers = sdk_providers(self)
        for name, value in (
            ("connection_spans", connection_spans),
            ("propagate_baggage", propagate_baggage),
            ("record_exceptions", record_exceptions),
        ):
            _require_bool(name, value)
        if exclude is not None and not callable(exclude):
            raise FeatureConfigurationError("exclude must be callable or None")
        from fastapi_canon.websockets.adapters.opentelemetry import WebSocketTelemetry  # noqa: PLC0415 -- load the optional dependency only when used

        return WebSocketTelemetry(
            tracing=self.tracing,
            metrics=self.metrics,
            tracer_provider=providers.tracer_provider,
            meter_provider=providers.meter_provider,
            connection_spans=connection_spans,
            propagate_baggage=propagate_baggage,
            record_exceptions=record_exceptions,
            exclude=exclude,
        )

    def finalizer(self) -> Callable[[], None] | None:
        return self.shutdown

    def providers(self, context: ProviderContext) -> tuple[Provider, ...]:
        return instrumentation_providers(context.parts, self, context.errors)

    def final_providers(self, context: ProviderContext) -> tuple[Provider, ...]:
        _reject_reserved_binding(context.providers)
        resources = self._resource_providers(context.providers)
        spans = resolve_spans(self)
        needs_root = callable(self.sdk) or (self.tracing and (spans.jobs or spans.mcp))
        components = dict.fromkeys(
            (
                *([""] if needs_root else []),
                *(provider.component for provider in (*context.providers, *resources)),
            )
        )
        return (
            *resources,
            *(
                self.provider(component=component, service=context.service)
                for component in components
            ),
        )

    def uninstrumented_ports(
        self,
        parts: Parts[Instrumentation | DeclaredPort],
        providers: Parts[Provider],
    ) -> Parts[type[Any]]:
        specs = tuple(_instrumentation(part) for _, part in parts)
        declared = frozenset((spec.component, spec.port) for spec in specs)
        ports = dict.fromkeys(undeclared_ports(providers, declared))
        adapters = self._resource_adapters() if ports else ()
        return tuple(
            (feature, port)
            for feature, port in ports
            if not any(adapter.accepts(port) for adapter in adapters)
        )

    def prepare(self, context: IntegrationContext) -> Installer | None:
        if not any((self.tracing, self.metrics, self.logs, self.port_metrics)):
            return None
        try:
            # smelt: ignore-next[architecture/import-cycle] -- native reads Telemetry
            from .native import (  # noqa: PLC0415 -- load the optional dependency only when used
                install,
                validate_app,
            )
        except ModuleNotFoundError as exc:
            if exc.name is None or not exc.name.startswith("opentelemetry"):
                raise
            raise MissingDependencyError(
                "Canon telemetry requires OpenTelemetry; install fastapi-canon[otel]",
                name=exc.name,
            ) from exc

        validate_app(context.app)
        return Installer(
            lambda app, container: install(app, self, container),
            before_routes=True,
            before_features=True,
        )

    def _validate_options(self) -> None:
        if not isinstance(self.operation_spans, bool | OperationSpans):
            raise FeatureConfigurationError(
                "operation_spans must be a bool or OperationSpans"
            )
        for name in (
            "port_spans",
            "port_metrics",
            "problem_details",
            "tracing",
            "metrics",
            "logs",
        ):
            _require_bool(name, getattr(self, name))
        for name in ("exclude", "shutdown"):
            value = getattr(self, name)
            if value is not None and not callable(value):
                raise FeatureConfigurationError(f"{name} must be callable or None")
        if self.sdk is not None and not isinstance(self.sdk, SdkProviders):
            if isinstance(self.sdk, type) and issubclass(self.sdk, SdkProviders):
                raise FeatureConfigurationError(
                    "Pass an instance such as SdkProviders() for sdk"
                )
            if not callable(self.sdk):
                raise FeatureConfigurationError(
                    "sdk must be SdkProviders, a factory or None"
                )
            if self.shutdown is not None:
                raise FeatureConfigurationError(
                    "an SDK factory handles its own shutdown"
                )
            takes_service(self.sdk)

    def _resource_providers(
        self, providers: tuple[Provider, ...]
    ) -> tuple[Provider, ...]:
        adapters = self._resource_adapters()
        if not adapters:
            return ()
        from .resources import resource_providers  # noqa: PLC0415 -- load the optional dependency only when used

        return resource_providers(providers, adapters)

    def _resource_adapters(self) -> Sequence[ResourceInstrumentation]:
        if not (self.tracing or self.metrics):
            return ()
        if self.resources is not None:
            return self.resources
        from .resources import default_resources  # noqa: PLC0415 -- load the optional dependency only when used

        return default_resources()


def instrumentation_providers(
    parts: Parts[Instrumentation | DeclaredPort],
    options: Telemetry,
    errors: ErrorLookup | None = None,
) -> tuple[Provider, ...]:
    registrations = tuple((feature, _instrumentation(part)) for feature, part in parts)
    seen: dict[tuple[str, type[Any]], str] = {}
    for feature, spec in registrations:
        port = spec.port
        key = (spec.component, port)
        if key in seen:
            raise FeatureConfigurationError(
                f"port {port.__name__} is instrumented more than once in "
                f"component {spec.component!r} by features {seen[key]!r} and "
                f"{feature!r}"
            )
        seen[key] = feature
    port_spans = options.tracing and options.port_spans
    if not registrations or not (port_spans or options.port_metrics):
        return ()
    from .ports import (  # noqa: PLC0415 -- load the optional dependency only when used
        create_instrumentation_providers,
    )

    return create_instrumentation_providers(registrations, options, errors)


def instrumented_methods(
    port: type[Any],
) -> tuple[tuple[str, Callable[..., Any]], ...]:
    return tuple(
        (name, method)
        for name, method in inspect.getmembers(port, inspect.iscoroutinefunction)
        if name == "__call__" or not name.startswith("_")
    )


def sdk_providers(options: Telemetry) -> SdkProviders:
    if callable(options.sdk):
        raise FeatureConfigurationError(
            "pass explicit providers or use Telemetry from the running app "
            "when the SDK is a factory"
        )
    return options.sdk or SdkProviders()


def resolve_spans(options: Telemetry) -> OperationSpans:
    value = options.operation_spans
    if isinstance(value, OperationSpans):
        return value
    return OperationSpans(fastapi=value, jobs=value, mcp=value)


def _job_tracing(options: Telemetry) -> JobTracing:
    return operation_spans(sdk_providers(options).tracer_provider, JobTracing)


def _mcp_tracing(options: Telemetry) -> McpTracing:
    return operation_spans(sdk_providers(options).tracer_provider, McpTracing)


def _instrumentation(part: Instrumentation | DeclaredPort) -> Instrumentation:
    return Instrumentation(part.port) if isinstance(part, DeclaredPort) else part


def _resources(
    resources: Sequence[ResourceInstrumentation] | None,
) -> tuple[ResourceInstrumentation, ...] | None:
    if resources is None:
        return None
    items = tuple(resources)
    if not all(isinstance(item, ResourceInstrumentation) for item in items):
        raise FeatureConfigurationError(
            "resources must contain ResourceInstrumentation instances"
        )
    return items


def _opener(
    sdk: Callable[..., AbstractContextManager[SdkProviders]], service: Service | None
) -> Callable[[], AbstractContextManager[SdkProviders]]:
    if not takes_service(sdk):
        return sdk
    if service is None:
        raise FeatureConfigurationError(
            "this Telemetry sdk takes the Service; pass service= to Composition"
        )
    return partial(sdk, service)


def _sdk_resource(
    sdk: Callable[[], AbstractContextManager[SdkProviders]],
) -> Callable[[], Iterator[SdkProviders]]:
    def enter() -> Iterator[SdkProviders]:
        with sdk() as providers:
            if not isinstance(providers, SdkProviders):
                raise FeatureConfigurationError("Telemetry sdk must yield SdkProviders")
            yield providers

    enter.__annotations__ = {"return": Iterator[SdkProviders]}
    return enter


def _owned(options: Telemetry) -> Callable[[SdkProviders], Telemetry]:

    def owned(providers: SdkProviders) -> Telemetry:
        return replace(options, sdk=providers)

    owned.__annotations__ = {
        "providers": Annotated[SdkProviders, FromComponent("")],
        "return": Telemetry,
    }
    return owned


def _reject_reserved_binding(providers: tuple[Provider, ...]) -> None:
    for provider in providers:
        if (
            any(
                factory.provides.type_hint is Telemetry
                for factory in provider.factories
            )
            or any(alias.provides.type_hint is Telemetry for alias in provider.aliases)
            or any(
                variable.provides.type_hint is Telemetry
                for variable in provider.context_vars
            )
        ):
            raise FeatureConfigurationError(
                "Telemetry is reserved by Composition; remove the custom binding"
            )
