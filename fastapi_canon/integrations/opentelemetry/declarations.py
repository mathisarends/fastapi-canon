from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from functools import partial
from typing import (
    TYPE_CHECKING,
    Any,
    Protocol,
    Self,
    runtime_checkable,
)

from starlette.types import Scope as ASGIScope

from fastapi_canon.errors import FeatureConfigurationError, MissingDependencyError
from fastapi_canon.integration import (
    DeclaredPort,
    ErrorLookup,
    Installer,
    IntegrationContext,
    Parts,
    ProviderContext,
    TelemetryIntegration,
    TelemetryPart,
)
from fastapi_canon.service import Service

if TYPE_CHECKING:
    from dishka import Provider
    from opentelemetry._logs import LoggerProvider
    from opentelemetry.metrics import MeterProvider
    from opentelemetry.trace import TracerProvider

    from fastapi_canon.websockets.adapters.opentelemetry import (
        OpenTelemetry,
    )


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
            f"{port.__name__}: Instrumentation requires public async methods or async __call__"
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


@dataclass(frozen=True, slots=True, kw_only=True)
class SdkProviders:
    tracer_provider: TracerProvider | None = None
    meter_provider: MeterProvider | None = None
    logger_provider: LoggerProvider | None = None


type SdkFactory = (
    Callable[[], AbstractContextManager[SdkProviders]]
    | Callable[[Service], AbstractContextManager[SdkProviders]]
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Telemetry(TelemetryIntegration):
    exclude: Callable[[ASGIScope], bool] | None = None
    operation_spans: bool = True
    port_spans: bool = True
    port_metrics: bool = False
    problem_details: bool = True
    tracing: bool = True
    metrics: bool = True
    logs: bool = True
    tracer_provider: TracerProvider | None = None
    meter_provider: MeterProvider | None = None
    logger_provider: LoggerProvider | None = None
    resources: Sequence[ResourceInstrumentation] | None = None
    shutdown: Callable[[], None] | None = None
    sdk: SdkFactory | None = None

    def __post_init__(self) -> None:
        self._validate_options()
        _reject_borrowed_with_sdk(self)
        object.__setattr__(self, "resources", _resources(self.resources))

    @classmethod
    def disabled(cls) -> Self:
        return cls(tracing=False, metrics=False, logs=False, port_spans=False)

    def provider(
        self, *, component: str = "", service: Service | None = None
    ) -> Provider:
        from dishka import Provider, Scope

        provider = Provider(component=component)
        if self.sdk is None:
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

    def websocket_middleware(self) -> OpenTelemetry:
        if self.sdk is not None:
            raise FeatureConfigurationError(
                "websocket_middleware() needs explicit providers; "
                "Telemetry(sdk=...) creates them only when the app starts"
            )
        from fastapi_canon.websockets.adapters.opentelemetry import (
            OpenTelemetry,
        )

        return OpenTelemetry(
            tracing=self.tracing,
            metrics=self.metrics,
            tracer_provider=self.tracer_provider,
            meter_provider=self.meter_provider,
        )

    def finalizer(self) -> Callable[[], None] | None:
        return self.shutdown

    def providers(self, context: ProviderContext) -> tuple[Provider, ...]:
        return instrumentation_providers(context.parts, self, context.errors)

    def final_providers(self, context: ProviderContext) -> tuple[Provider, ...]:
        _reject_reserved_binding(context.providers)
        resources = self._resource_providers(context.providers)
        components = dict.fromkeys(
            (
                *([""] if self.sdk is not None else []),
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
        declared = _declared_ports(parts, providers)
        ports = dict.fromkeys(_undeclared_ports(providers, declared))
        adapters = self._resource_adapters() if ports else ()
        return tuple(
            (feature, port)
            for feature, port in ports
            if not any(adapter.accepts(port) for adapter in adapters)
        )

    def prepare(self, context: IntegrationContext) -> Installer | None:
        if not (self.tracing or self.metrics or self.logs or self.port_metrics):
            return None
        try:
            # smelt: ignore-next[architecture/import-cycle] -- factory cycle
            from .native import (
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
        for name in (
            "operation_spans",
            "port_spans",
            "port_metrics",
            "problem_details",
            "tracing",
            "metrics",
            "logs",
        ):
            if not isinstance(getattr(self, name), bool):
                raise FeatureConfigurationError(f"{name} must be a bool")
        for name in ("exclude", "shutdown"):
            value = getattr(self, name)
            if value is not None and not callable(value):
                raise FeatureConfigurationError(f"{name} must be callable or None")
        if self.sdk is not None:
            if not callable(self.sdk):
                raise FeatureConfigurationError("sdk must be a factory or None")
            _takes_service(self.sdk)

    def _resource_providers(
        self, providers: tuple[Provider, ...]
    ) -> tuple[Provider, ...]:
        if not (self.tracing or self.metrics) or self.resources == ():
            return ()
        from .resources import resource_providers

        return resource_providers(providers, self._resource_adapters())

    def _resource_adapters(self) -> Sequence[ResourceInstrumentation]:
        if self.resources is not None:
            return self.resources
        from .resources import default_resources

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
                f"component {spec.component!r} by features {seen[key]!r} and {feature!r}"
            )
        seen[key] = feature
    if not registrations or not (
        (options.tracing and options.port_spans) or options.port_metrics
    ):
        return ()
    from .ports import (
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


def _declared_ports(
    parts: Parts[Instrumentation | DeclaredPort], providers: Parts[Provider]
) -> set[tuple[str, type[Any]]]:
    declared = {
        (spec.component, spec.port)
        for spec in (_instrumentation(part) for _, part in parts)
    }
    for _, provider in providers:
        component = provider.component or ""
        for alias in provider.aliases:
            if (component, alias.provides.type_hint) in declared:
                declared.add((component, alias.source.type_hint))
    return declared


def _undeclared_ports(
    providers: Parts[Provider], declared: set[tuple[str, type[Any]]]
) -> Iterator[tuple[str, type[Any]]]:
    for feature, provider in providers:
        for factory in provider.factories:
            provided = factory.provides.type_hint
            if (
                isinstance(provided, type)
                and (provider.component or "", provided) not in declared
                and instrumented_methods(provided)
            ):
                yield feature, provided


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


def _reject_borrowed_with_sdk(options: Telemetry) -> None:
    borrowed = (
        options.tracer_provider,
        options.meter_provider,
        options.logger_provider,
        options.shutdown,
    )
    if options.sdk is not None and any(item is not None for item in borrowed):
        raise FeatureConfigurationError(
            "sdk owns the providers; remove tracer_provider, meter_provider, "
            "logger_provider and shutdown"
        )


def _opener(
    sdk: Callable[..., AbstractContextManager[SdkProviders]], service: Service | None
) -> Callable[[], AbstractContextManager[SdkProviders]]:
    if not _takes_service(sdk):
        return sdk
    if service is None:
        raise FeatureConfigurationError(
            "this Telemetry sdk takes the Service; pass service= to Composition"
        )
    return partial(sdk, service)


def _takes_service(sdk: Callable[..., object]) -> bool:
    try:
        parameters = inspect.signature(sdk).parameters.values()
    except (TypeError, ValueError):
        return False
    required = [
        parameter
        for parameter in parameters
        if parameter.default is parameter.empty
        and parameter.kind not in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
    ]
    if len(required) > 1 or any(
        parameter.kind is parameter.KEYWORD_ONLY for parameter in required
    ):
        raise FeatureConfigurationError(
            "sdk must take no parameter or the Service as its only parameter"
        )
    return bool(required)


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
    from typing import Annotated

    from dishka import FromComponent

    def owned(providers: SdkProviders) -> Telemetry:
        return replace(
            options,
            sdk=None,
            tracer_provider=providers.tracer_provider,
            meter_provider=providers.meter_provider,
            logger_provider=providers.logger_provider,
        )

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
