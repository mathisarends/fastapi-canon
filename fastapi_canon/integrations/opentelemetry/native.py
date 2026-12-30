from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager, nullcontext
from functools import cache
from typing import Any, Never, override

from dishka import AsyncContainer
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.utils import (
    is_http_instrumentation_enabled,
    is_instrumentation_enabled,
    suppress_instrumentation,
)
from opentelemetry.trace import Span, SpanContext, SpanKind, Status, StatusCode
from starlette.types import ASGIApp, Lifespan, Receive, Scope, Send

from fastapi_canon.error.delivery import install_problem_observer
from fastapi_canon.errors import FeatureConfigurationError

from .declarations import Telemetry, resolve_spans, sdk_providers
from .operations import excluded

_CONFIGURATION_FIELDS = frozenset(
    {
        "auto_configure",
        "tracing",
        "metrics",
        "logs",
        "operation_spans",
        "exclude",
        "tracer_provider",
        "meter_provider",
        "logger_provider",
    }
)


def validate_app(app: FastAPI) -> None:
    if not isinstance(getattr(app, "_telemetry", None), dict):
        raise FeatureConfigurationError(
            "Canon telemetry requires the native telemetry configuration of "
            "FastAPI >=0.165"
        )
    if not _CONFIGURATION_FIELDS.issubset(app._telemetry):
        raise FeatureConfigurationError(
            "unsupported FastAPI telemetry configuration; the native telemetry "
            "fields changed"
        )
    if app.middleware_stack is not None:
        raise FeatureConfigurationError("install telemetry before the app starts")


def install(
    app: FastAPI, options: Telemetry, container: AsyncContainer | None
) -> Lifespan[FastAPI] | None:
    config = app._telemetry
    config.update(
        {
            "auto_configure": False,
            "operation_spans": resolve_spans(options).fastapi,
            "exclude": lambda scope: (
                _skip(scope, options)
                or (scope["type"] == "http" and not is_http_instrumentation_enabled())
            ),
        }
    )
    app.add_middleware(_RequestContext, options=options)
    if options.problem_details:
        install_problem_observer(app, _problem)
    if not callable(options.sdk):
        _use_providers(app, options)
        return None
    if container is None:
        raise FeatureConfigurationError("Telemetry(sdk=...) requires a container")
    config.update({"tracing": False, "metrics": False, "logs": False})

    @asynccontextmanager
    async def start(_app: FastAPI) -> AsyncGenerator[None, None]:
        owned = await container.get(Telemetry)
        _use_providers(app, owned)
        yield

    return start


def _use_providers(app: FastAPI, options: Telemetry) -> None:
    if options.tracing or options.metrics:
        app.state.canon_websocket_telemetry = cache(options.websocket_middleware)
    providers = sdk_providers(options)
    app._telemetry.update(
        {
            "tracing": options.tracing,
            "metrics": options.metrics,
            "logs": options.logs,
            "tracer_provider": _ServerProvider(providers.tracer_provider),
            "meter_provider": providers.meter_provider,
            "logger_provider": providers.logger_provider,
        }
    )


def _problem(scope: Scope, code: str, status: int) -> None:
    span = scope.get("_canon_server_span")
    if isinstance(span, _ServerSpan):
        span.set_attribute("canon.problem.code", code)
        if status >= 500:
            span.problem = code
            span.set_attribute("error.type", code)
            span.set_status(StatusCode.ERROR)


def _skip(scope: Scope, options: Telemetry) -> bool:
    key = f"_canon_telemetry_excluded_{id(options)}"
    if key not in scope:
        scope[key] = options.exclude is not None and options.exclude(scope)
    if scope[key]:
        return True
    return scope["type"] == "http" and (
        excluded.get() or not is_instrumentation_enabled()
    )


class _RequestContext:
    def __init__(self, app: ASGIApp, options: Telemetry) -> None:
        self.app = app
        self.options = options

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        skip = _skip(scope, self.options)
        http = scope["type"] == "http"
        if not http and not skip:
            factory = getattr(scope["app"].state, "canon_websocket_telemetry", None)
            if factory is not None:
                from fastapi_canon.websockets.adapters import add_websocket_middleware  # noqa: PLC0415 -- load the optional dependency only when used

                add_websocket_middleware(scope, factory())
        exclusion = excluded.set(skip)
        scope["_canon_server_span"] = (
            None
            if skip or (http and not is_http_instrumentation_enabled())
            else trace.get_current_span()
        )
        server_span = scope["_canon_server_span"]
        if http and isinstance(server_span, _ServerSpan):
            server_span.scope = scope
            server_span.details = self.options.problem_details
        try:
            with suppress_instrumentation() if http and skip else nullcontext():
                await self.app(scope, receive, send)
        finally:
            excluded.reset(exclusion)


class _ServerProvider(trace.TracerProvider):
    def __init__(self, provider: trace.TracerProvider | None) -> None:
        self.provider = provider

    @override
    def get_tracer(
        self,
        instrumenting_module_name: str,
        instrumenting_library_version: str | None = None,
        schema_url: str | None = None,
        attributes: Mapping[str, Any] | None = None,
        **_kwargs: Never,
    ) -> trace.Tracer:
        return _ServerTracer(
            trace.get_tracer(
                instrumenting_module_name,
                instrumenting_library_version,
                tracer_provider=self.provider,
                schema_url=schema_url,
                attributes=attributes,
            )
        )


class _ServerTracer(trace.Tracer):
    def __init__(self, tracer: trace.Tracer) -> None:
        self.tracer = tracer

    # smelt: ignore-next[typing/implicit-keyword-contract] -- OpenTelemetry Tracer.start_span signature
    def start_span(self, *args: Any, **kwargs: Any) -> Span:
        kind = kwargs.get("kind", args[2] if len(args) > 2 else SpanKind.INTERNAL)
        if kind == SpanKind.SERVER and kwargs.get("attributes"):
            kwargs["attributes"] = {
                key: value
                for key, value in kwargs["attributes"].items()
                if key not in {"url.path", "url.query"}
            }
        span = self.tracer.start_span(*args, **kwargs)
        return _ServerSpan(span) if kind == SpanKind.SERVER else span

    def start_as_current_span(self, *args: Any, **kwargs: Any) -> Any:
        return self.tracer.start_as_current_span(*args, **kwargs)


class _ServerSpan(Span):
    def __init__(self, span: Span) -> None:
        self.span = span
        self.problem: str | None = None
        self.scope: Scope | None = None
        self.details = True

    def end(self, end_time: int | None = None) -> None:
        scope, self.scope = self.scope, None
        if scope is not None and (outcome := scope.get("_canon_stream_outcome")):
            self.span.set_attribute(
                "canon.stream.outcome", "cancelled" if outcome == "aborted" else outcome
            )
            if outcome == "error":
                self.span.set_status(StatusCode.ERROR)
                if self.details and (code := scope.get("_canon_stream_code")):
                    self.problem = code
                    self.span.set_attribute("canon.problem.code", code)
        if self.problem is not None:
            self.span.set_attribute("error.type", self.problem)
        self.span.end(end_time)

    def get_span_context(self) -> SpanContext:
        return self.span.get_span_context()

    def is_recording(self) -> bool:
        return self.span.is_recording()

    def set_attribute(self, key: str, value: Any) -> None:
        self.span.set_attribute(key, value)

    def set_attributes(self, attributes: Mapping[str, Any]) -> None:
        self.span.set_attributes(attributes)

    def add_event(self, *args: Any, **kwargs: Any) -> None:
        self.span.add_event(*args, **kwargs)

    def add_link(self, *args: Any, **kwargs: Any) -> None:
        self.span.add_link(*args, **kwargs)

    def update_name(self, name: str) -> None:
        self.span.update_name(name)

    def set_status(
        self, status: Status | StatusCode, description: str | None = None
    ) -> None:
        self.span.set_status(status, description)

    def record_exception(self, *args: Any, **kwargs: Any) -> None:
        self.span.record_exception(*args, **kwargs)
