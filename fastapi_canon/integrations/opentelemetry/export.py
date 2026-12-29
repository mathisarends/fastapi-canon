from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi_canon.errors import FeatureConfigurationError, MissingDependencyError
from fastapi_canon.service import Service

from .console import service_resource
from .sdk import SdkFactory, SdkProviders


def otlp(
    *,
    endpoint: str | None = None,
) -> Callable[[Service], AbstractContextManager[SdkProviders]]:
    if endpoint is not None:
        _check_endpoint(endpoint, "endpoint")
    return _Otlp(endpoint)


def configured_sdk(
    sdk: SdkProviders | SdkFactory | None, *, tracing: bool, metrics: bool, logs: bool
) -> SdkProviders | SdkFactory | None:
    if sdk is not None and not isinstance(sdk, _Otlp):
        return sdk
    if os.getenv("OTEL_SDK_DISABLED", "").strip().lower() == "true":
        return None
    signals = {
        signal
        for signal, enabled in (
            ("traces", tracing),
            ("metrics", metrics),
            ("logs", logs),
        )
        if enabled and (sdk is not None or _enabled(signal))
    }
    if not signals:
        return None
    selected = _Otlp(sdk.endpoint if sdk is not None else None, frozenset(signals))
    selected.validate()
    return selected


def _enabled(signal: str) -> bool:
    key = signal.upper()
    exporter = os.getenv(f"OTEL_{key}_EXPORTER", "").strip().lower()
    if exporter:
        return exporter == "otlp"
    return bool(
        os.getenv(f"OTEL_EXPORTER_OTLP_{key}_ENDPOINT")
        or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    )


def _check_environment(key: str) -> None:
    specific = f"OTEL_EXPORTER_OTLP_{key}_ENDPOINT"
    option = specific if os.getenv(specific) else "OTEL_EXPORTER_OTLP_ENDPOINT"
    if endpoint := os.getenv(option):
        _check_endpoint(endpoint, option)
    protocol = os.getenv(
        f"OTEL_EXPORTER_OTLP_{key}_PROTOCOL",
        os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf"),
    )
    if protocol.strip().lower() != "http/protobuf":
        raise FeatureConfigurationError(
            f"Set OTEL_EXPORTER_OTLP_{key}_PROTOCOL=http/protobuf "
            "or supply a custom SDK"
        )


def _check_endpoint(value: str, option: str) -> None:
    try:
        parts = urlsplit(value)
        valid = (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and not parts.username
            and not parts.password
            and not parts.query
            and not parts.fragment
            and (parts.port is None or parts.port > 0)
        )
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise FeatureConfigurationError(
            f"{option} must be an HTTP(S) collector URL "
            "without credentials, query or fragment"
        )


@dataclass(frozen=True, slots=True)
class _Otlp:
    endpoint: str | None
    signals: frozenset[str] = frozenset({"traces", "metrics"})

    def validate(self) -> None:
        if self.endpoint is None:
            for signal in self.signals:
                _check_environment(signal.upper())

    def _url(self, signal: str) -> str | None:
        if self.endpoint is not None:
            return f"{self.endpoint.rstrip('/')}/v1/{signal}"
        return None

    @contextmanager
    def __call__(self, service: Service) -> Iterator[SdkProviders]:
        self.validate()
        try:
            from opentelemetry.exporter.otlp.proto.http._log_exporter import (  # noqa: PLC2701 -- the log SDK is public only here
                OTLPLogExporter,
            )
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
                OTLPMetricExporter,
            )
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )
            from opentelemetry.sdk._logs import LoggerProvider  # noqa: PLC2701 -- the log SDK is public only here
            from opentelemetry.sdk._logs.export import BatchLogRecordProcessor  # noqa: PLC2701 -- the log SDK is public only here
            from opentelemetry.sdk.metrics import MeterProvider
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
        except ModuleNotFoundError as exc:
            raise MissingDependencyError(
                "OTLP export requires fastapi-canon[otel-otlp]",
                name=exc.name,
            ) from exc

        resource = service_resource(service)
        with ExitStack() as stack:
            tracer = None
            if "traces" in self.signals:
                tracer = TracerProvider(resource=resource, shutdown_on_exit=False)
                stack.callback(tracer.shutdown)
                tracer.add_span_processor(
                    BatchSpanProcessor(OTLPSpanExporter(endpoint=self._url("traces")))
                )
            meter = None
            if "metrics" in self.signals:
                reader = PeriodicExportingMetricReader(
                    OTLPMetricExporter(endpoint=self._url("metrics"))
                )
                meter = MeterProvider(
                    resource=resource, metric_readers=[reader], shutdown_on_exit=False
                )
                stack.callback(meter.shutdown)
            logger = None
            if "logs" in self.signals:
                logger = LoggerProvider(resource=resource, shutdown_on_exit=False)
                stack.callback(logger.shutdown)
                logger.add_log_record_processor(
                    BatchLogRecordProcessor(OTLPLogExporter(endpoint=self._url("logs")))
                )
            yield SdkProviders(
                tracer_provider=tracer, meter_provider=meter, logger_provider=logger
            )
