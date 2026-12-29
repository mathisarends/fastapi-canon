import asyncio
import json
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import baggage, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF
from opentelemetry.trace import SpanKind, StatusCode

from fastapi_canon import Composition, Error, Feature, Inject, Router, WebSocket, public
from fastapi_canon.integrations import Telemetry
from fastapi_canon.integrations.opentelemetry import SdkProviders
from fastapi_canon.websockets import (
    BinaryInput,
    BinaryOutput,
    ConnectionClose,
    Limits,
    RequestScope,
    Socket,
)
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.groups import binary_stream
from tests.fixtures.websocket_calls import group_of, server_for, socket_of
from tests.fixtures.websockets import app_for
from tests.unit.websockets.tasks import serve, served
from tests.unit.websockets.testing import (
    CallFailed,
    InMemorySocket,
    WebSocketTestClient,
    refused_handshake,
)


@pytest.fixture
def providers():
    exporter = InMemorySpanExporter()
    tracer = TracerProvider()
    tracer.add_span_processor(SimpleSpanProcessor(exporter))
    reader = InMemoryMetricReader()
    meter = MeterProvider(metric_readers=[reader])
    yield SdkProviders(tracer_provider=tracer, meter_provider=meter), exporter, reader
    tracer.shutdown()
    meter.shutdown()


def points(reader, name):
    data = reader.get_metrics_data()
    if data is None:
        return []
    return [
        point
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        if scope.scope.name == "fastapi_canon.websockets"
        for metric in scope.metrics
        if metric.name == name
        for point in metric.data.data_points
    ]


def total(reader, name, **labels):
    return sum(
        point.value
        for point in points(reader, name)
        if all(point.attributes.get(k) == v for k, v in labels.items())
    )


@pytest.mark.parametrize("include_baggage", [False, True])
async def test_per_request_contexts_are_remote_independent_and_detached(
    providers, include_baggage
):
    async with asyncio.timeout(10):
        sdk, exporter, _ = providers
        router = Router(requires=public, namespace="trace")
        entered = asyncio.Queue()
        release = asyncio.Event()
        baggage_values = []

        @router.ws.method()
        async def wait() -> str:
            baggage_values.append(baggage.get_baggage("tenant"))
            await entered.put(trace.get_current_span().get_span_context().trace_id)
            await release.wait()
            return "ok"

        server = server_for(
            router,
            middleware=[
                Telemetry(sdk=sdk).websocket_middleware(
                    propagate_baggage=include_baggage
                )
            ],
        )
        parent_ids = ["1" * 32, "2" * 32]
        requests = [
            {
                "jsonrpc": "2.0",
                "id": i,
                "method": "trace.wait",
                "meta": {
                    "traceparent": f"00-{trace_id}-{'3' * 16}-01",
                    "baggage": "tenant=private",
                },
            }
            for i, trace_id in enumerate(parent_ids, 1)
        ]
        batch = asyncio.create_task(server.handle(requests))
        assert {await entered.get(), await entered.get()} == {
            int(x, 16) for x in parent_ids
        }
        assert not trace.get_current_span().get_span_context().is_valid
        release.set()
        assert all(result.result == "ok" for result in await batch)
        assert baggage_values == (["private"] * 2 if include_baggage else [None] * 2)
        assert baggage.get_baggage("tenant") is None
        release.clear()
        task = asyncio.create_task(server.handle(requests[0]))
        await entered.get()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not trace.get_current_span().get_span_context().is_valid
        release.set()
        await server.handle(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "trace.wait",
                "meta": {"traceparent": "invalid"},
            }
        )
        last = exporter.get_finished_spans()[-1]
        assert last.instrumentation_scope.name == "fastapi_canon.websockets"
        assert last.parent is None
        assert last.context.trace_id not in {int(x, 16) for x in parent_ids}
        assert all(
            "private" not in str(span.attributes)
            for span in exporter.get_finished_spans()
        )


async def test_request_metadata_overrides_handshake_and_links_connection(providers):
    async with asyncio.timeout(10):
        sdk, exporter, _ = providers
        router = Router(requires=public, namespace="trace")

        @router.ws.method()
        async def ping() -> str:
            return "pong"

        service = ServiceDefinition(
            middleware=[Telemetry(sdk=sdk).websocket_middleware(connection_spans=True)]
        )
        service.socket("/ws", groups=[group_of(router)])
        handshake_id, request_id = "1" * 32, "2" * 32
        socket = InMemorySocket(
            "/ws", headers={"traceparent": f"00-{handshake_id}-{'3' * 16}-01"}
        )
        async with served(service, socket):
            await socket.wait_handshake()
            for identifier, metadata in [
                (1, {"traceparent": f"00-{request_id}-{'4' * 16}-01"}),
                (2, None),
                (3, {}),
            ]:
                request = {"jsonrpc": "2.0", "id": identifier, "method": "trace.ping"}
                if metadata is not None:
                    request["meta"] = metadata
                await socket.client_send(json.dumps(request))
                assert json.loads(await socket.client_receive())["result"] == "pong"
        spans = exporter.get_finished_spans()
        connection = next(span for span in spans if span.name == "WS /ws")
        calls = [span for span in spans if span.name == "trace.ping"]
        assert calls[0].context.trace_id == int(request_id, 16)
        assert calls[0].parent.is_remote
        assert calls[0].parent.span_id == int("4" * 16, 16)
        assert calls[0].links[0].context.span_id == connection.context.span_id
        assert calls[1].parent is None
        assert calls[1].context.trace_id not in {
            int(handshake_id, 16),
            int(request_id, 16),
        }
        assert calls[1].links[0].context.span_id == connection.context.span_id
        assert calls[2].parent is None
        assert calls[2].context.trace_id not in {
            int(handshake_id, 16),
            int(request_id, 16),
        }
        assert calls[2].links[0].context.span_id == connection.context.span_id
        assert not trace.get_current_span().get_span_context().is_valid


@pytest.mark.parametrize("include_baggage", [False, True])
async def test_remote_handshake_baggage_requires_opt_in(providers, include_baggage):
    sdk, _, _ = providers
    router = Router(requires=public, namespace="trace")

    @router.ws.method()
    async def baggage_value() -> str | None:
        return baggage.get_baggage("tenant")

    service = ServiceDefinition(
        middleware=[
            Telemetry(sdk=sdk).websocket_middleware(propagate_baggage=include_baggage)
        ]
    )
    service.socket("/ws", groups=[group_of(router)])
    async with WebSocketTestClient(
        app_for(service), "/ws", headers={"baggage": "tenant=private"}
    ) as client:
        result = await client.request("trace.baggage_value")
        assert result == ("private" if include_baggage else None)
    assert baggage.get_baggage("tenant") is None


async def test_subscription_metadata_parents_controls_and_generator(providers):
    async with asyncio.timeout(10):
        sdk, exporter, _ = providers
        router = Router(requires=public, namespace="updates")
        stream_parent = asyncio.get_running_loop().create_future()

        @router.ws.stream()
        async def values() -> AsyncIterator[int]:
            stream_parent.set_result(trace.get_current_span().get_span_context())
            yield 1
            await asyncio.Event().wait()

        service = ServiceDefinition(
            middleware=[Telemetry(sdk=sdk).websocket_middleware()]
        )
        service.socket("/ws", groups=[group_of(router)])
        socket = InMemorySocket("/ws")
        async with served(service, socket):
            await socket.client_send(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "updates.values.open",
                        "meta": {"traceparent": f"00-{'1' * 32}-{'2' * 16}-01"},
                    }
                )
            )
            ack = json.loads(await socket.client_receive())
            await socket.client_receive()
            parent = await stream_parent
            await socket.client_send(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "updates.values.cancel",
                        "params": ack["result"],
                        "meta": {"traceparent": f"00-{'3' * 32}-{'4' * 16}-01"},
                    }
                )
            )
            assert json.loads(await socket.client_receive())["result"] is None
        spans = {span.name: span for span in exporter.get_finished_spans()}
        subscribed = spans["updates.values.open"]
        assert subscribed.context.trace_id == int("1" * 32, 16)
        assert parent.span_id == subscribed.context.span_id
        assert spans["updates.values.cancel"].context.trace_id == int("3" * 32, 16)
        assert not trace.get_current_span().get_span_context().is_valid


async def test_stream_tracing_and_metrics_are_live_and_parent_child(providers):
    sdk, exporter, reader = providers
    instrumentation = Telemetry(sdk=sdk).websocket_middleware()
    router = Router(namespace="media")
    custom = sdk.tracer_provider.get_tracer("application")

    @binary_stream(group_of(router))
    async def frames(session_id: str) -> AsyncIterator[bytes]:
        with custom.start_as_current_span("encode"):
            yield b"one"
        await asyncio.Event().wait()

    mounted_service = ServiceDefinition(middleware=[instrumentation])
    mounted_service.stream("/sessions/{session_id}/media", frames)
    async with WebSocketTestClient(
        app_for(mounted_service), "/sessions/secret/media"
    ) as client:
        assert await client.next_frame() == b"one"
        assert total(reader, "canon.websocket.stream.frames") == 1
        assert total(reader, "canon.websocket.stream.bytes") == 3
        assert total(reader, "canon.websocket.streams.active") == 1
        assert total(reader, "canon.websocket.connections.active") == 1
        assert all(
            span.name != "media.frames" for span in exporter.get_finished_spans()
        )
    spans = {span.name: span for span in exporter.get_finished_spans()}
    assert spans["encode"].parent.span_id == spans["media.frames"].context.span_id
    assert spans["media.frames"].kind is SpanKind.INTERNAL
    assert spans["media.frames"].status.status_code is StatusCode.UNSET
    assert total(reader, "canon.websocket.streams.active") == 0
    assert total(reader, "canon.websocket.connections.active") == 0
    assert total(reader, "canon.websocket.streams") == 1
    assert "secret" not in str(spans["media.frames"].attributes)
    assert "jsonrpc" not in str(spans["media.frames"].attributes)


async def test_duplex_counts_empty_messages_and_excludes_input_end(providers):
    sdk, exporter, reader = providers
    router = Router(namespace="voice")

    @binary_stream(group_of(router))
    async def echo(frames: Inject[BinaryInput], output: Inject[BinaryOutput]) -> None:
        async for frame in frames:
            await output.send(frame)

    mounted_service = ServiceDefinition(
        middleware=[Telemetry(sdk=sdk).websocket_middleware()]
    )
    mounted_service.stream("/voice", echo)
    async with WebSocketTestClient(app_for(mounted_service), "/voice") as client:
        for frame in (b"", b"abc"):
            await client.send_frame(frame)
            assert await client.next_frame() == frame
        await client.end_input()
        await client.closed()
    directions = ("inbound", "outbound")
    frames = [
        total(
            reader,
            "canon.websocket.stream.frames",
            **{"canon.websocket.direction": direction},
        )
        for direction in directions
    ]
    sizes = [
        total(
            reader,
            "canon.websocket.stream.bytes",
            **{"canon.websocket.direction": direction},
        )
        for direction in directions
    ]
    assert frames == [2, 2]
    assert sizes == [3, 3]
    assert len(exporter.get_finished_spans()) == 1


async def test_declared_error_is_reported_by_its_code(providers):
    sdk, exporter, reader = providers
    router = Router(requires=public, namespace="tasks")

    class TaskMissing(Exception):
        pass

    @router.ws.method(
        raises=[Error(error=TaskMissing, status=404, code="task_not_found")]
    )
    async def rename() -> None:
        raise TaskMissing

    server = server_for(
        router,
        middleware=[Telemetry(sdk=sdk).websocket_middleware()],
    )
    await server.handle({"jsonrpc": "2.0", "id": 1, "method": "tasks.rename"})
    (span,) = exporter.get_finished_spans()
    assert span.attributes["error.type"] == "task_not_found"
    assert span.attributes["rpc.response.status_code"] == "-32000"
    failed = {"canon.websocket.outcome": "error"}
    assert total(reader, "canon.websocket.calls", **failed) == 1


@pytest.mark.parametrize("record_exceptions", [False, True])
async def test_stream_failures_preserve_original_exception(
    providers, record_exceptions
):
    sdk, exporter, reader = providers
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def broken() -> AsyncIterator[bytes]:
        yield b"first"
        raise ValueError("private error text")

    mounted_service = ServiceDefinition(
        middleware=[
            Telemetry(sdk=sdk).websocket_middleware(record_exceptions=record_exceptions)
        ]
    )
    mounted_service.stream("/broken", broken)
    async with WebSocketTestClient(app_for(mounted_service), "/broken") as client:
        assert await client.next_frame() == b"first"
        await client.closed()
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes["error.type"] == "internal_error"
    assert bool(span.events) is record_exceptions
    assert total(reader, "canon.websocket.streams.active") == 0


async def test_requests_have_separate_spans_with_transport_parent(providers):
    sdk, exporter, reader = providers
    router = Router(requires=public, namespace="demo")
    custom = sdk.tracer_provider.get_tracer("application")

    @router.ws.method()
    async def ping() -> str:
        with custom.start_as_current_span("child"):
            await asyncio.sleep(0)
        return "pong"

    server = server_for(
        router,
        middleware=[Telemetry(sdk=sdk).websocket_middleware()],
    )
    with custom.start_as_current_span("transport") as parent:
        result = await server.handle(
            [{"jsonrpc": "2.0", "id": i, "method": "demo.ping"} for i in (1, 2)]
        )
        assert all(response.result == "pong" for response in result)
        assert trace.get_current_span() is parent
    spans = exporter.get_finished_spans()
    calls = [span for span in spans if span.name == "demo.ping"]
    children = [span for span in spans if span.name == "child"]
    assert len(calls) == len(children) == 2
    assert all(
        call.parent.span_id == parent.get_span_context().span_id for call in calls
    )
    assert {child.parent.span_id for child in children} == {
        call.context.span_id for call in calls
    }
    assert all(call.kind is SpanKind.SERVER for call in calls)
    assert total(reader, "canon.websocket.calls") == 2
    assert total(reader, "canon.websocket.calls.active") == 0


async def test_handshake_is_linked_without_parenting_calls_or_recording_unknown_names(
    providers,
):
    sdk, exporter, _reader = providers
    router = Router(requires=public, namespace="demo")

    @router.ws.method()
    async def ping() -> str:
        return "pong"

    mounted_service = ServiceDefinition(
        middleware=[Telemetry(sdk=sdk).websocket_middleware()]
    )
    mounted_service.socket("/ws", groups=[group_of(router)])
    trace_id = "12345678901234567890123456789012"
    parent_id = "1234567890123456"
    async with WebSocketTestClient(
        app_for(mounted_service),
        "/ws",
        headers={"TraceParent": f"00-{trace_id}-{parent_id}-01"},
    ) as client:
        assert await client.request("demo.ping") == "pong"
        with pytest.raises(CallFailed):
            await client.request("attacker-controlled-private-name")
    calls = exporter.get_finished_spans()
    assert len(calls) == 2
    assert all(span.parent is None for span in calls)
    assert len({span.context.trace_id for span in calls}) == 2
    assert all(span.context.trace_id != int(trace_id, 16) for span in calls)
    assert all(span.links[0].context.span_id == int(parent_id, 16) for span in calls)
    unknown = next(span for span in calls if span.name == "jsonrpc")
    assert "rpc.method" not in unknown.attributes
    assert "attacker-controlled" not in str(unknown.attributes)
    assert unknown.status.status_code is StatusCode.ERROR
    assert not trace.get_current_span().get_span_context().is_valid


@pytest.mark.parametrize(
    "tracing,metrics", [(False, True), (True, False), (False, False)]
)
async def test_signal_settings_are_independent(providers, tracing, metrics):
    sdk, exporter, reader = providers
    router = Router(requires=public, namespace="demo")

    @router.ws.method()
    async def ping() -> None:
        pass

    server = server_for(
        router,
        middleware=[
            Telemetry(
                sdk=sdk,
                tracing=tracing,
                metrics=metrics,
            ).websocket_middleware()
        ],
    )
    await server.handle({"jsonrpc": "2.0", "id": 1, "method": "demo.ping"})
    assert bool(exporter.get_finished_spans()) is tracing
    assert bool(points(reader, "canon.websocket.calls")) is metrics


async def test_excluded_connections_are_isolated(providers):
    sdk, exporter, reader = providers
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def frames() -> AsyncIterator[bytes]:
        yield b"one"
        await asyncio.Event().wait()

    mounted_service = ServiceDefinition(
        middleware=[
            Telemetry(sdk=sdk).websocket_middleware(
                exclude=lambda scope: scope.endpoint.path == "/excluded"
            )
        ]
    )
    mounted_service.stream("/excluded", frames)
    other = Router(namespace="other")

    @binary_stream(group_of(other))
    async def other_frames() -> AsyncIterator[bytes]:
        yield b"two"
        await asyncio.Event().wait()

    mounted_service.stream("/included", other_frames)
    app = app_for(mounted_service)
    async with (
        WebSocketTestClient(app, "/excluded") as excluded,
        WebSocketTestClient(app, "/included") as included,
    ):
        assert await excluded.next_frame() == b"one"
        assert await included.next_frame() == b"two"
        assert total(reader, "canon.websocket.stream.frames") == 1
    assert [span.name for span in exporter.get_finished_spans()] == [
        "other.other_frames"
    ]


def test_composed_apps_add_real_websocket_spans_and_clean_up(providers):
    sdk, exporter, reader = providers
    demo = Router(requires=public, namespace="demo")

    @demo.ws.method()
    async def ping() -> str:
        return "pong"

    endpoint = WebSocket(
        requires=public, middleware=[Telemetry(sdk=sdk).websocket_middleware()]
    )
    feature = Feature(name="demo", routers=[demo])
    web = Composition(features=[feature], websocket=endpoint).build(FastAPI())
    with TestClient(web) as client, client.websocket_connect("/ws") as socket:
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "demo.ping"})
        assert socket.receive_json()["result"] == "pong"
    spans = [span for span in exporter.get_finished_spans() if span.name == "demo.ping"]
    assert len(spans) == 1
    assert total(reader, "canon.websocket.connections.active") == 0


def test_base_and_integrations_imports_do_not_require_optional_dependencies():
    script = """
import sys
import fastapi

# Required FastAPI versions may have their own OTel dependency. Isolate the
# WebSocket integration check after framework startup, then block fresh OTel imports.
for name in list(sys.modules):
    if name == "opentelemetry" or name.startswith("opentelemetry."):
        del sys.modules[name]

class Block:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] in {"opentelemetry"}:
            raise ModuleNotFoundError("blocked", name=fullname)
sys.meta_path.insert(0, Block())
import fastapi_canon.websockets
import fastapi_canon.websockets.adapters

assert fastapi_canon.websockets.Middleware
try:
    import fastapi_canon.websockets.adapters.opentelemetry
except ModuleNotFoundError as error:
    assert "fastapi-canon[otel]" in str(error)
else:
    raise AssertionError("optional integration should fail without OTEL")
"""
    subprocess.run([sys.executable, "-c", script], check=True, timeout=120)


@pytest.fixture
def unsampled_tracer():
    tracer = TracerProvider(sampler=ALWAYS_OFF)
    yield tracer
    tracer.shutdown()


async def test_metrics_work_with_trace_sampling_disabled(providers, unsampled_tracer):
    original, _, reader = providers
    sdk = SdkProviders(
        tracer_provider=unsampled_tracer, meter_provider=original.meter_provider
    )
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def frames() -> AsyncIterator[bytes]:
        yield b"one"

    mounted_service = ServiceDefinition(
        middleware=[Telemetry(sdk=sdk).websocket_middleware()]
    )
    mounted_service.stream("/media", frames)
    await serve(mounted_service, InMemorySocket("/media"))
    assert total(reader, "canon.websocket.stream.frames") == 1


async def test_subscription_control_calls_are_instrumented(providers):
    sdk, exporter, reader = providers
    router = Router(requires=public, namespace="updates")

    @router.ws.stream()
    async def values() -> AsyncIterator[int]:
        yield 1
        await asyncio.Event().wait()

    mounted_service = ServiceDefinition(
        middleware=[Telemetry(sdk=sdk).websocket_middleware()]
    )
    mounted_service.socket("/ws", groups=[group_of(router)])
    async with WebSocketTestClient(app_for(mounted_service), "/ws") as client:
        subscription = await client.request("updates.values.open")
        await client.next_notification()
        await client.request("updates.values.cancel", subscription)
        with pytest.raises(CallFailed):
            await client.request("updates.values.cancel", {"streamId": 1})
    assert [span.name for span in exporter.get_finished_spans()] == [
        "updates.values.open",
        "updates.values.cancel",
        "updates.values.cancel",
    ]
    assert total(reader, "canon.websocket.calls") == 3
    assert (
        total(reader, "canon.websocket.calls", **{"canon.websocket.outcome": "error"})
        == 1
    )
    assert total(reader, "canon.websocket.notifications") == 1


async def test_request_exclusion_and_optional_connection_span(providers):
    sdk, exporter, reader = providers
    router = Router(requires=public, namespace="demo")

    @router.ws.method()
    async def ping() -> str:
        return "pong"

    instrumentation = Telemetry(sdk=sdk).websocket_middleware(
        connection_spans=True,
        exclude=lambda scope: (
            isinstance(scope, RequestScope) and scope.request.request_id == 1
        ),
    )
    mounted_service = ServiceDefinition(middleware=[instrumentation])
    mounted_service.socket("/ws", groups=[group_of(router)])
    async with WebSocketTestClient(app_for(mounted_service), "/ws") as client:
        assert await client.request("demo.ping") == "pong"
        assert await client.request("demo.ping") == "pong"
    spans = {span.name: span for span in exporter.get_finished_spans()}
    assert set(spans) == {"WS /ws", "demo.ping"}
    assert spans["demo.ping"].parent is None
    assert (
        spans["demo.ping"].links[0].context.span_id == spans["WS /ws"].context.span_id
    )
    assert total(reader, "canon.websocket.calls") == 1


@pytest.mark.parametrize("failed_send", [False, True])
async def test_failed_sends_and_invalid_input_are_not_counted(providers, failed_send):
    sdk, exporter, reader = providers
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def frames(output: Inject[BinaryOutput]) -> None:
        if failed_send:
            await output.send(b"unused")
        await asyncio.Event().wait()

    class Socket(InMemorySocket):
        async def send_bytes(self, data):
            raise RuntimeError("send failed")

    mounted_service = ServiceDefinition(
        middleware=[Telemetry(sdk=sdk).websocket_middleware()]
    )
    mounted_service.stream("/media", frames, limits=Limits(max_message_bytes=2))
    socket = Socket("/media")
    if not failed_send:
        await socket.client_send(b"too large")
    await serve(mounted_service, socket)
    assert total(reader, "canon.websocket.stream.frames") == 0
    assert total(reader, "canon.websocket.streams.active") == 0
    assert total(reader, "canon.websocket.connections.active") == 0
    assert socket.closed[0] is (
        ConnectionClose.INTERNAL_ERROR
        if failed_send
        else ConnectionClose.PROTOCOL_ERROR
    )
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR


def waiting_app(sdk):
    router = Router(namespace="demo")

    @socket_of(router)
    async def wait(socket: Inject[Socket]) -> None:
        await socket.send("ready")
        await socket.receive()

    mounted_service = ServiceDefinition(
        middleware=[Telemetry(sdk=sdk).websocket_middleware(connection_spans=True)]
    )
    mounted_service.socket("/demo", wait)
    return app_for(mounted_service)


def test_sockets_measure_live_connections_and_accepted_duration(providers):
    sdk, exporter, reader = providers
    web = waiting_app(sdk)
    with TestClient(web) as client, client.websocket_connect("/demo") as socket:
        assert socket.receive_text() == "ready"
        assert total(reader, "canon.websocket.connections.active") == 1
        socket.send_text("close")
        assert socket.receive()["code"] == 1000
    assert total(reader, "canon.websocket.connections.active") == 0
    assert (
        total(
            reader,
            "canon.websocket.connections",
            **{"canon.websocket.outcome": "accepted"},
        )
        == 1
    )
    assert (
        total(
            reader,
            "canon.websocket.connections",
            **{"canon.websocket.outcome": "failed"},
        )
        == 0
    )
    (duration,) = points(reader, "canon.websocket.connections.duration")
    assert duration.count == 1
    assert duration.sum > 0
    assert duration.attributes["canon.websocket.close"] == "normal"
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code is StatusCode.UNSET


def test_peer_disconnects_keep_the_connection_span_successful(providers):
    sdk, exporter, reader = providers
    web = waiting_app(sdk)
    with TestClient(web) as client, client.websocket_connect("/demo") as socket:
        assert socket.receive_text() == "ready"
        socket.close(1000)
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code is StatusCode.UNSET
    assert total(reader, "canon.websocket.connections") == 1
    assert total(reader, "canon.websocket.connections.active") == 0


async def test_refused_handshakes_are_counted_by_code(providers):
    sdk, exporter, reader = providers
    mounted_service = ServiceDefinition(
        middleware=[Telemetry(sdk=sdk).websocket_middleware(connection_spans=True)]
    )
    mounted_service.socket(
        "/ws", groups=[group_of(Router(namespace="demo"))], subprotocol="demo.v1"
    )
    await refused_handshake(app_for(mounted_service), "/ws")
    (point,) = points(reader, "canon.websocket.connections")
    assert point.value == 1
    assert point.attributes["canon.websocket.outcome"] == "http_400"
    assert not points(reader, "canon.websocket.connections.active")
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes["error.type"] == "http_400"


def _configured_router(options):
    router = Router(requires=public, namespace="media")

    @router.stream(
        "/frames",
        media_type="application/octet-stream",
        middleware=[options.websocket_middleware(connection_spans=True)],
    )
    async def frames() -> AsyncIterator[bytes]:
        yield b"frame"

    return router


def _read_stream(router, telemetry):
    feature = Feature(name="media", routers=[router])
    app = Composition(features=[feature], telemetry=telemetry).build(FastAPI())
    with TestClient(app) as client, client.websocket_connect("/frames") as socket:
        assert socket.receive_bytes() == b"frame"
        assert socket.receive()["code"] == 1000


def _socket_spans(exporter):
    return [
        span.name
        for span in exporter.get_finished_spans()
        if span.instrumentation_scope.name == "fastapi_canon.websockets"
    ]


@pytest.mark.parametrize("use_factory", [False, True])
def test_configured_stream_uses_installed_providers_once(providers, use_factory):
    sdk, exporter, reader = providers

    @contextmanager
    def open_sdk():
        yield sdk

    _read_stream(
        _configured_router(Telemetry()), Telemetry(sdk=open_sdk if use_factory else sdk)
    )
    assert _socket_spans(exporter) == ["media.frames", "WS /frames"]
    assert total(reader, "canon.websocket.stream.frames") == 1
    assert total(reader, "canon.websocket.streams") == 1


@pytest.fixture
def custom_tracer():
    other = InMemorySpanExporter()
    tracer = TracerProvider()
    tracer.add_span_processor(SimpleSpanProcessor(other))
    custom = Telemetry(sdk=SdkProviders(tracer_provider=tracer))
    yield custom, other
    tracer.shutdown()


def test_reused_middleware_keeps_apps_and_explicit_providers_separate(
    providers, custom_tracer
):
    sdk, exporter, reader = providers
    custom, other = custom_tracer
    router = _configured_router(Telemetry())
    _read_stream(router, Telemetry(sdk=sdk))
    _read_stream(router, custom)
    _read_stream(_configured_router(custom), Telemetry(sdk=sdk))
    assert _socket_spans(exporter) == ["media.frames", "WS /frames"]
    assert _socket_spans(other) == ["media.frames", "WS /frames"] * 2
    assert total(reader, "canon.websocket.streams") == 2


def test_connection_and_app_signal_settings_are_respected(providers):
    sdk, exporter, reader = providers
    _read_stream(_configured_router(Telemetry(metrics=False)), Telemetry(sdk=sdk))
    _read_stream(_configured_router(Telemetry()), Telemetry(sdk=sdk, tracing=False))
    assert _socket_spans(exporter) == ["media.frames", "WS /frames"]
    assert total(reader, "canon.websocket.streams") == 1
