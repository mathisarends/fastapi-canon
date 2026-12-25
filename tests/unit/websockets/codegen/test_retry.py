import asyncio
from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter

from fastapi_canon import Router
from fastapi_canon.websockets.codegen import (
    PythonClientOptions,
    TypeScriptClientOptions,
    build_ir,
)
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.openrpc import render_openrpc
from fastapi_canon.websockets.testing import InMemorySocketFactory
from tests.fixtures.contracts import WEBSOCKET_SERVER
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websocket_runtime import (
    write_python_runtime,
    write_typescript_runtime,
)
from tests.fixtures.websockets import app_for
from tests.unit.websockets.codegen.transport_pool import Clock, Transport


def test_idempotency_round_trips_contract_and_both_generated_metadata(tmp_path):
    router = Router(namespace="reads")

    @router.ws.method(idempotent=True)
    async def value() -> int:
        return 1

    @router.ws.method()
    async def mutate() -> None:
        pass

    document = render_openrpc(
        group_of(router).protocol, title="Reads", connections=(WEBSOCKET_SERVER,)
    )
    assert group_of(router).protocol.method("reads.value").idempotent
    assert document["methods"][0]["x-canon-idempotent"] is True
    assert "x-canon-idempotent" not in document["methods"][1]
    ir = build_ir(document)
    assert [route.idempotent for route in ir.operations] == [True, False]
    write_python_runtime(
        document, tmp_path / "python", PythonClientOptions(package="reads_client")
    )
    write_typescript_runtime(
        document, tmp_path / "typescript", TypeScriptClientOptions()
    )
    assert "idempotent=True" in (tmp_path / "python/websocket/routes.py").read_text()
    assert "idempotent: true" in (tmp_path / "typescript/routes.ts").read_text()
    with pytest.raises(ProtocolDefinitionError, match="idempotent"):
        Router(namespace="invalid").ws.method(idempotent=1)


async def retries_the_lost_response(client_module, client, route):
    assert await client._core.request(route) == 42


async def reports_the_lost_response(client_module, client, route):
    with pytest.raises(client_module.WebSocketConnectionLostError) as raised:
        await client._core.request(route)
    assert raised.value.sent


@pytest.mark.parametrize(
    ("idempotent", "requests", "expected_executions"),
    [(False, reports_the_lost_response, 1), (True, retries_the_lost_response, 2)],
    ids=["mutation", "idempotent"],
)
async def test_retry_after_execution_and_lost_response(
    client_module, pool_runtime, idempotent, requests, expected_executions
):
    executions = 0
    router = Router(namespace="reads")

    @router.ws.method(idempotent=idempotent)
    async def value() -> int:
        nonlocal executions
        executions += 1
        return 42

    service = ServiceDefinition()
    service.socket("/ws", groups=[group_of(router)])

    def configure(socket, attempt):
        if attempt == 1:
            socket.server_to_client.drop_after = 0

    async with (
        InMemorySocketFactory(app_for(service), configure=configure) as factory,
        client_module.GreetingClient.connect(
            socket_factory=factory,
            reconnect=True,
            reconnect_random=lambda: 0,
            retry_attempts=1,
            lazy=True,
        ) as client,
    ):
        route = pool_runtime.WebSocketRouteInfo(
            method="reads.value",
            connection="primary",
            result_adapter=TypeAdapter(int),
            idempotent=idempotent,
        )
        await requests(client_module, client, route)
        assert executions == expected_executions


async def succeeds_after_retry(runtime, core, route, error):
    assert await core.request(route) == "ok"


async def surfaces_the_original_error(runtime, core, route, error):
    with pytest.raises(runtime.WebSocketConnectionLostError) as raised:
        await core.request(route)
    assert raised.value is error


@pytest.mark.parametrize(
    ("sent", "idempotent", "retries", "requests"),
    [
        (False, False, 1, succeeds_after_retry),
        (True, True, 1, succeeds_after_retry),
        (True, False, 0, surfaces_the_original_error),
    ],
)
async def test_delivery_certainty_and_default_disabled(
    pool_runtime, sent, idempotent, retries, requests
):
    count = 0
    error = pool_runtime.WebSocketConnectionLostError(sent=sent)

    class Flaky(Transport):
        async def request(self, method, params=None, *, metadata=None):
            nonlocal count
            count += 1
            if count == 1:
                raise error
            return "ok"

    transport = Flaky()
    source = SimpleNamespace(
        get=lambda _: asyncio.sleep(0, transport),
        aclose=transport.aclose,
        retry_delay_seconds=lambda _: 0,
    )
    core = pool_runtime.WebSocketClientCore(source, retry_attempts=1)
    route = pool_runtime.WebSocketRouteInfo(
        method="work", result_adapter=TypeAdapter(str), idempotent=idempotent
    )
    await requests(pool_runtime, core, route, error)
    assert count == 1 + retries
    await core.aclose()
    count = 0
    disabled = pool_runtime.WebSocketClientCore(source)
    with pytest.raises(pool_runtime.WebSocketConnectionLostError):
        await disabled.request(route)
    assert count == 1
    await disabled.aclose()


async def expire_deadline(runtime, core, task, total):
    total.reschedule(asyncio.get_running_loop().time())
    with pytest.raises(runtime.WebSocketRequestTimeoutError):
        await task


async def cancel_retry(runtime, core, task, total):
    task.cancel("stop retry")
    with pytest.raises(asyncio.CancelledError, match="stop retry"):
        await task


async def close_client(runtime, core, task, total):
    await core.aclose()
    with pytest.raises(runtime.WebSocketConnectionLostError):
        await task


@pytest.mark.parametrize(
    "finish",
    [expire_deadline, cancel_retry, close_client],
    ids=["deadline", "cancel", "close"],
)
async def test_retry_backoff_stays_within_logical_deadline_and_cleans_up(
    pool_runtime, monkeypatch, finish
):
    async with asyncio.timeout(10):
        before = asyncio.all_tasks()
        clock = Clock(monkeypatch, pool_runtime)
        delayed = asyncio.Event()
        calls = 0

        class Flaky(Transport):
            async def request(self, method, params=None, *, metadata=None):
                nonlocal calls
                calls += 1
                raise pool_runtime.WebSocketConnectionLostError(sent=False)

        transport = Flaky()

        async def acquire(_):
            return transport

        def delay(_):
            delayed.set()
            return 100

        source = SimpleNamespace(
            get=acquire,
            aclose=transport.aclose,
            request_timeout_seconds=5,
            retry_delay_seconds=delay,
        )
        core = pool_runtime.WebSocketClientCore(source, retry_attempts=3)
        route = pool_runtime.WebSocketRouteInfo(
            method="work", result_adapter=TypeAdapter(str)
        )
        task = asyncio.create_task(core.request(route))
        _, total = await clock.timers.get()
        await delayed.wait()
        await finish(pool_runtime, core, task, total)
        assert calls == 1
        await core.aclose()
        assert not asyncio.all_tasks() - before


async def test_per_attempt_timeout_can_retry_without_resetting_total_budget(
    pool_runtime, monkeypatch
):
    async with asyncio.timeout(10):
        clock = Clock(monkeypatch, pool_runtime)
        sent = asyncio.Event()
        attempts = 0

        class SlowFirst(Transport):
            async def request(self, method, params=None, *, metadata=None):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    sent.set()
                    await asyncio.Future()
                return "ok"

        transport = SlowFirst()

        async def acquire(_):
            return transport

        source = SimpleNamespace(
            get=acquire,
            aclose=transport.aclose,
            request_timeout_seconds=5,
            retry_delay_seconds=lambda _: 0,
        )
        core = pool_runtime.WebSocketClientCore(
            source, retry_attempts=1, retry_attempt_timeout_seconds=1
        )
        route = pool_runtime.WebSocketRouteInfo(
            method="read", result_adapter=TypeAdapter(str), idempotent=True
        )
        task = asyncio.create_task(core.request(route))
        _, total = await clock.timers.get()
        _, first = await clock.timers.get()
        await sent.wait()
        first.reschedule(asyncio.get_running_loop().time())
        assert await task == "ok"
        assert attempts == 2
        assert not total.expired()
        assert clock.timers.qsize() == 1
        await core.aclose()
