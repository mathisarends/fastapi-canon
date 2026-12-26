import asyncio
import importlib
import subprocess
import sys
from contextlib import asynccontextmanager
from copy import deepcopy

import pytest
from opentelemetry import propagate, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import TypeAdapter

from fastapi_canon import Router
from fastapi_canon.integrations import Telemetry
from fastapi_canon.integrations.opentelemetry import SdkProviders
from fastapi_canon.testing import InMemorySocketFactory
from fastapi_canon.websockets.codegen import PythonClientOptions
from fastapi_canon.websockets.definition import ServiceDefinition
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websocket_runtime import write_python_runtime
from tests.fixtures.websockets import app_for
from tests.unit.websockets.codegen.transport_pool import Transport


class InjectMetadata:
    @asynccontextmanager
    async def request(self, call):
        propagate.inject(call.metadata)
        yield


async def test_python_middleware_injects_active_trace_into_real_no_params_call(
    client_module,
):
    baseline = asyncio.all_tasks()
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    router = Router(namespace="trace")

    @router.ws.method()
    async def ping() -> str:
        return "pong"

    service = ServiceDefinition(
        middleware=[
            Telemetry(
                sdk=SdkProviders(tracer_provider=provider), metrics=False
            ).websocket_middleware()
        ]
    )
    service.socket("/ws", groups=[group_of(router)])
    runtime = importlib.import_module(f"{client_module.__name__}.internal")
    async with (
        InMemorySocketFactory(app_for(service)) as factory,
        client_module.GreetingClient.connect(
            socket_factory=factory, lazy=True, middleware=[InjectMetadata()]
        ) as client,
    ):
        with provider.get_tracer("test").start_as_current_span("caller") as caller:
            route = runtime.WebSocketRouteInfo(
                method="trace.ping",
                connection="primary",
                result_adapter=TypeAdapter(str),
            )
            assert await client._core.request(route) == "pong"
            assert trace.get_current_span() is caller
    span = next(
        item for item in exporter.get_finished_spans() if item.name == "trace.ping"
    )
    assert span.parent.is_remote
    assert span.parent.span_id == caller.get_span_context().span_id
    assert not asyncio.all_tasks() - baseline
    provider.shutdown()


@pytest.mark.parametrize(
    "metadata",
    [
        pytest.param({"other": "x"}, id="unknown-key"),
        pytest.param({"baggage": "x" * 4096}, id="oversized-baggage"),
        pytest.param({"traceparent": 42}, id="non-string-traceparent"),
    ],
)
async def test_bad_client_metadata_is_observed_and_never_sent_or_retried(
    pool_runtime, metadata
):
    seen, sent = [], []

    class Middleware:
        @asynccontextmanager
        async def request(self, call):
            call.metadata.update(metadata)
            try:
                yield
            finally:
                seen.append(call.outcome.error)

    class Adapter(Transport):
        async def request(self, method, params=None, **options):
            sent.append(method)

    core = pool_runtime.WebSocketClientCore(
        Adapter(), middleware=[Middleware()], supports_metadata=True, retry_attempts=2
    )
    with pytest.raises(ValueError) as raised:
        await core.request(pool_runtime.WebSocketRouteInfo("ping", TypeAdapter(str)))
    assert seen == [raised.value] and not sent
    await core.aclose()


async def test_contract_capability_and_current_transport_typing(
    document, tmp_path, pool_runtime
):
    old = deepcopy(document)
    old.pop("x-canon-request-metadata")
    write_python_runtime(old, tmp_path / "old", PythonClientOptions(package="old"))
    assert (
        "supports_metadata=False" in (tmp_path / "old/websocket/client.py").read_text()
    )
    consumer = tmp_path / "adapter_types.py"
    consumer.write_text(
        """
from collections.abc import AsyncIterator, Mapping
from typing import Any
from old.websocket import ClientTransport
from old.websocket.internal import WebSocketClientCore

class Adapter:
    async def request(self, method: str, params: dict[str, Any] | None = None,
                      *, metadata: Mapping[str, str] | None = None) -> Any:
        return None
    async def stream_messages(self) -> AsyncIterator[dict[str, Any]]:
        yield {}
    async def aclose(self) -> None:
        pass

transport: ClientTransport = Adapter()
client = WebSocketClientCore(transport)
""",
        encoding="utf-8",
    )
    checked = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            "-m",
            "pyright",
            "--pythonpath",
            sys.executable,
            "--pythonversion",
            "3.12",
            str(consumer),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr

    class Inject:
        @asynccontextmanager
        async def request(self, call):
            call.metadata["traceparent"] = "invalid"
            yield

    adapter = Transport()
    core = pool_runtime.WebSocketClientCore(adapter, middleware=[Inject()])
    with pytest.raises(ValueError, match="contract does not support"):
        await core.request(pool_runtime.WebSocketRouteInfo("ping", TypeAdapter(str)))
    await core.aclose()
    core = pool_runtime.WebSocketClientCore(Transport())
    assert (
        await core.request(pool_runtime.WebSocketRouteInfo("ping", TypeAdapter(str)))
        == "ok"
    )
    await core.aclose()


async def test_subscription_controls_each_carry_middleware_metadata(pool_runtime):
    sent = []

    class Inject:
        @asynccontextmanager
        async def request(self, call):
            call.metadata["traceparent"] = "context"
            yield

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            sent.append((method, metadata))
            if method.endswith(".open"):
                return {"streamId": "one"}
            return None

        async def stream_messages(self):
            yield {
                "jsonrpc": "2.0",
                "method": "updates",
                "params": {"streamId": "one", "payload": "ready"},
            }
            await asyncio.Event().wait()

    core = pool_runtime.WebSocketClientCore(
        Adapter(), middleware=[Inject()], supports_metadata=True
    )
    update = pool_runtime.WebSocketStreamInfo("updates", TypeAdapter(str))
    stream = core.open_message_stream(update)
    assert await anext(stream) == "ready"
    await stream.aclose()
    assert sent == [
        ("updates.open", {"traceparent": "context"}),
        ("updates.cancel", {"traceparent": "context"}),
    ]
    await core.aclose()
