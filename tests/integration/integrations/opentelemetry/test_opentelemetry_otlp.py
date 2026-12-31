import os
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest
from fastapi import FastAPI
from opentelemetry import metrics, trace

from fastapi_canon import Application, Feature, Router, Service
from fastapi_canon.errors import FeatureConfigurationError, MissingDependencyError
from fastapi_canon.integrations.opentelemetry import (
    SdkProviders,
    Telemetry,
    console,
    otlp,
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.startswith("OTEL_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


@pytest.fixture
def collector() -> Iterator[tuple[str, dict[str, bytes]]]:
    received: dict[str, bytes] = {}

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            received[self.path] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", received
        finally:
            server.shutdown()
            thread.join(timeout=3)


async def test_environment_exports_http_signals_on_shutdown_without_global_changes(
    collector: tuple[str, dict[str, bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base, received = collector
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", base + "/collector")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "otlp")
    monkeypatch.setenv("OTEL_METRICS_EXPORTER", "otlp")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", base + "/custom")
    tracer, meter = trace.get_tracer_provider(), metrics.get_meter_provider()
    router = Router()

    @router.get("/orders")
    async def get_orders() -> str:
        return "ok"

    app = Application(
        service="store-api",
        features=[Feature(name="orders", routers=[router])],
        integrations=[Telemetry()],
    ).build(FastAPI())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/orders")).status_code == 200
        assert trace.get_tracer_provider() is tracer
        assert metrics.get_meter_provider() is meter
    assert set(received) == {"/collector/v1/traces", "/custom"}
    assert b"GET /orders" in received["/collector/v1/traces"]
    assert b"store-api" in received["/custom"]
    assert b"http.server.request.duration" in received["/custom"]
    assert trace.get_tracer_provider() is tracer
    assert metrics.get_meter_provider() is meter


async def test_explicit_endpoint_overrides_environment_and_respects_enabled_signals(
    collector: tuple[str, dict[str, bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base, received = collector
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "invalid-but-ignored")
    monkeypatch.setenv("OTEL_LOGS_EXPORTER", "none")
    options = Telemetry(sdk=otlp(endpoint=base + "/"), metrics=False, logs=True)
    async with Application(
        service="queue", integrations=[options]
    ).container() as container:
        sdk = (await container.get(Telemetry)).sdk
        assert isinstance(sdk, SdkProviders)
        assert sdk.tracer_provider is not None
        assert sdk.meter_provider is None
        assert sdk.logger_provider is not None
        with sdk.tracer_provider.get_tracer("test").start_as_current_span("work"):
            sdk.logger_provider.get_logger("test").emit(body="claimed")
    assert set(received) == {"/v1/traces", "/v1/logs"}
    assert b"claimed" in received["/v1/logs"]
    assert b"work" in received["/v1/traces"]


def test_no_implicit_export_or_override_of_managed_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Telemetry().sdk is None
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    assert callable(Telemetry().sdk)
    assert Telemetry.disabled().sdk is None
    providers = SdkProviders()
    assert Telemetry(sdk=providers).sdk is providers
    factory = console()
    assert Telemetry(sdk=factory).sdk is factory
    assert Telemetry(shutdown=lambda: None).sdk is None
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "none")
    monkeypatch.setenv("OTEL_METRICS_EXPORTER", "none")
    assert Telemetry().sdk is None
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "otlp")
    assert callable(Telemetry().sdk)
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    assert Telemetry().sdk is None
    assert Telemetry(sdk=otlp()).sdk is None


def test_reject_unsupported_environment_protocol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "otlp")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc")
    with pytest.raises(FeatureConfigurationError, match="http/protobuf"):
        Telemetry()
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL", "http/protobuf")
    assert callable(Telemetry().sdk)


@pytest.mark.parametrize(
    "endpoint",
    [
        "",
        "collector:4318",
        "grpc://collector",
        "http://user:secret@collector",
        "http://[host",
        "http://host:99999",
    ],
)
def test_invalid_base_url_does_not_log_credentials(endpoint: str) -> None:
    with pytest.raises(FeatureConfigurationError, match="endpoint") as caught:
        otlp(endpoint=endpoint)
    assert "secret" not in str(caught.value)


def test_environment_credentials_require_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://secret@collector:4318")
    with pytest.raises(
        FeatureConfigurationError, match="OTEL_EXPORTER_OTLP_ENDPOINT"
    ) as caught:
        Telemetry()
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OTEL_EXPORTER_OTLP_ENDPOINT", "http://secret@collector:4318"),
        ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://collector?token=secret"),
        ("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL", "grpc"),
    ],
)
def test_explicit_otlp_validates_environment_when_no_url_is_supplied(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(FeatureConfigurationError, match=name) as caught:
        Telemetry(sdk=otlp(), metrics=False)
    assert "secret" not in str(caught.value)


async def test_otlp_checks_the_effective_url_when_the_sdk_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://secret@collector:4318")
    key = "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
    monkeypatch.setenv(key, "http://collector:4318/v1/traces")
    options = Telemetry(sdk=otlp(), metrics=False)
    monkeypatch.setenv(key, "http://collector:4318/v1/traces?token=secret")
    async with Application(
        service="test", integrations=[options]
    ).container() as container:
        with pytest.raises(FeatureConfigurationError, match=key):
            await container.get(Telemetry)


def test_missing_exporter_points_to_optional_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        sys.modules, "opentelemetry.exporter.otlp.proto.http.trace_exporter", None
    )
    with (
        pytest.raises(MissingDependencyError, match="otel-otlp"),
        otlp()(Service(name="test")),
    ):
        pytest.fail("the exporter must be installed")


def test_failed_metric_setup_closes_traces(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_METRIC_EXPORT_INTERVAL", "-1")
    existing = set(threading.enumerate())
    with pytest.raises(ValueError, match="interval"), otlp()(Service(name="test")):
        pytest.fail("startup should have failed")
    started = set(threading.enumerate()) - existing
    assert not [thread for thread in started if thread.name.startswith("OtelBatch")]
