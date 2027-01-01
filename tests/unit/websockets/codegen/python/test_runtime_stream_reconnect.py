import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing

import pytest
from pydantic import TypeAdapter

from fastapi_canon import Router
from fastapi_canon.testing import InMemorySocketFactory
from fastapi_canon.websockets.definition import ServiceDefinition
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websockets import app_for
from tests.unit.websockets.codegen.client_sockets import ControlledSocket
from tests.unit.websockets.codegen.helpers import cancelled_on_exit
from tests.unit.websockets.codegen.transport_pool import pool
from tests.unit.websockets.conftest import GreetingSaid


class StreamTransport:
    def __init__(self):
        self.closed = asyncio.get_running_loop().create_future()
        self.messages = asyncio.Queue()
        self.started = asyncio.Event()
        self.processed = asyncio.Queue()
        self.active = 0
        self.opened = 0

    async def request(self, method, params=None, *, metadata=None):
        if method == "update.cancel":
            return None
        assert method == "update.open"
        self.opened += 1
        return {"streamId": str(self.opened)}

    async def stream_messages(self):
        self.active += 1
        self.started.set()
        try:
            while True:
                item = await self.messages.get()
                if isinstance(item, BaseException):
                    raise item
                yield item
                self.processed.put_nowait(item)
        finally:
            self.active -= 1

    def emit(self, value, stream_id="1"):
        self.messages.put_nowait(
            {
                "jsonrpc": "2.0",
                "method": "update",
                "params": {"streamId": stream_id, "payload": {"value": value}},
            }
        )

    def drop(self, runtime):
        error = runtime.WebSocketConnectionLostError(sent=False, close_code=1012)
        self.closed.set_result(error)
        self.messages.put_nowait(error)

    async def aclose(self):
        if not self.closed.done():
            self.closed.set_result(None)


def updates(core, runtime):
    return core.open_message_stream(
        runtime.WebSocketStreamInfo(
            method="update",
            connection="a",
            payload_adapter=TypeAdapter(dict[str, int]),
        ),
        on_reopen=lambda: None,
    )


async def test_streams_resume_against_a_real_served_endpoint(generated_client):
    events = asyncio.Queue()
    router = Router(namespace="greeting")

    @router.ws.stream()
    async def changed() -> AsyncIterator[GreetingSaid]:
        while True:
            yield GreetingSaid(text=await events.get())

    service = ServiceDefinition()
    service.socket("/ws", groups=[group_of(router)])
    service.freeze()
    resumed = asyncio.Event()
    async with (
        asyncio.timeout(5),
        InMemorySocketFactory(app_for(service)) as factory,
        generated_client.GreetingClient.connect(
            socket_factory=factory,
            lazy=True,
            reconnect=True,
            request_timeout_seconds=None,
        ) as client,
        client.greeting.changed(on_reopen=resumed.set) as changes,
    ):
        events.put_nowait("first")
        assert (await anext(changes)).text == "first"
        second = asyncio.create_task(anext(changes))
        async with cancelled_on_exit(second):
            await factory.sockets[0].client_disconnect(1012, "restart")
            await resumed.wait()
            events.put_nowait("second")
            assert (await second).text == "second"
        assert factory.attempts == 2


async def test_ten_reconnects_share_one_pump_and_retire_old_hubs(pool_runtime):
    before = asyncio.all_tasks()
    created = asyncio.Queue()
    transports, states = [], []

    async def factory(*args, **kwargs):
        transport = StreamTransport()
        transports.append(transport)
        created.put_nowait(transport)
        return transport

    source = pool(
        pool_runtime,
        factory,
        reconnect=True,
        on_state_change=lambda *event: states.append(event),
    )
    core = pool_runtime.WebSocketClientCore(source)

    left, right = updates(core, pool_runtime), updates(core, pool_runtime)
    async with aclosing(core), aclosing(right), aclosing(left):
        async with asyncio.timeout(3):
            for generation in range(11):
                calls = [
                    asyncio.create_task(anext(iterator)) for iterator in (left, right)
                ]
                if generation:
                    transports[-1].drop(pool_runtime)
                transport = await created.get()
                await transport.started.wait()
                while transport.opened != 2:
                    await asyncio.sleep(0)
                transport.emit(generation)
                transport.emit(generation, "2")
                for value in await asyncio.gather(*calls):
                    assert value == {"value": generation}
                assert transport.active == 1
                assert len(core._hubs) == 1
                assert all(t.active == 0 for t in transports[:-1])
            assert len([event for event in states if event[1] == "reconnecting"]) == 10
            assert not core.closed.done()
            await left.aclose()
            assert len(next(iter(core._hubs.values())).subscribers) == 1
    assert not core._hubs
    assert not asyncio.all_tasks() - before


async def test_overflow_callback_failure_is_reported_once_and_delivery_continues(
    pool_runtime, caplog
):
    async with asyncio.timeout(10):
        transport = StreamTransport()

        async def factory(*args, **kwargs):
            return transport

        def broken(*event):
            raise ValueError("observer failed")

        core = pool_runtime.WebSocketClientCore(
            pool(pool_runtime, factory),
            stream_queue_size=1,
            stream_overflow="drop_oldest",
            on_stream_overflow=broken,
        )
        stream = updates(core, pool_runtime)
        first = asyncio.create_task(anext(stream))
        await transport.started.wait()
        transport.emit(0)
        await first
        await transport.processed.get()
        for value in (1, 2, 3, 4):
            transport.emit(value)
        for _ in range(4):
            await transport.processed.get()
        assert core.dropped_stream_messages == 3
        assert (await anext(stream))["value"] == 4
        assert (
            len(
                [
                    record
                    for record in caplog.records
                    if record.message == "WebSocket overflow callback failed"
                ]
            )
            == 1
        )
        await stream.aclose()
        await core.aclose()


async def test_subscriber_overflow_counts_are_cumulative(pool_runtime):
    async with asyncio.timeout(10):
        transport = StreamTransport()

        async def factory(*args, **kwargs):
            return transport

        source = pool(pool_runtime, factory)
        events = []
        core = pool_runtime.WebSocketClientCore(
            source,
            stream_queue_size=1,
            stream_overflow="drop_oldest",
            on_stream_overflow=lambda *event: events.append(event),
        )
        stream = updates(core, pool_runtime)
        async with aclosing(core), aclosing(stream):
            first = asyncio.create_task(anext(stream))
            await transport.started.wait()
            transport.emit(1)
            assert (await first)["value"] == 1
            await transport.processed.get()
            for value in (2, 3, 4):
                transport.emit(value)
            for _ in range(3):
                await transport.processed.get()
            assert core.dropped_stream_messages == 2
            assert events == [("update", 1, "subscriber"), ("update", 2, "subscriber")]
            assert (await anext(stream))["value"] == 4


async def test_stream_overflow_fails_by_default_and_preserves_other_consumers(
    pool_runtime,
):
    transport = StreamTransport()
    reports = []
    core = pool_runtime.WebSocketClientCore(
        transport,
        stream_queue_size=1,
        on_stream_overflow=lambda *event: reports.append(event),
    )
    async with (
        asyncio.timeout(2),
        aclosing(core),
        updates(core, pool_runtime) as slow,
        updates(core, pool_runtime) as fast,
    ):
        transport.emit(1)
        transport.emit(2)
        transport.emit(3, "2")
        assert (await anext(fast))["value"] == 3
        with pytest.raises(pool_runtime.WebSocketTransportError) as failed:
            await anext(slow)
        assert failed.value.code == "stream_overflow"
        assert reports == [("update", 1, "subscriber")]


@pytest.mark.parametrize(
    "terminal",
    [
        pytest.param({"complete": True}, id="complete"),
        pytest.param({"error": {}}, id="error"),
        pytest.param({"payload": 1, "cursor": "a"}, id="replayable"),
    ],
)
async def test_lossy_transport_preserves_terminal_and_replayable_messages(
    websocket_runtime, terminal
):
    socket = ControlledSocket()
    transport = websocket_runtime.WebSocketTransport(
        socket, stream_queue_size=1, stream_overflow="drop_oldest"
    )
    transport.start_stream_messages()
    async with aclosing(transport), asyncio.timeout(2):
        for params in (terminal, {"payload": 2}):
            socket.inbox.put_nowait(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "method": "update",
                        "params": {"streamId": "s", **params},
                    }
                )
            )
        failed = await transport.closed
        assert failed.code == "stream_overflow"


def test_stream_options_are_validated_before_the_connection_opens(generated_client):
    for options in (
        {"stream_queue_size": True},
        {"stream_queue_size": 0},
        {"stream_overflow": "unknown"},
    ):
        with pytest.raises(ValueError):
            generated_client.GreetingClient.connect(lazy=True, **options)


async def test_transport_overflow_counts_drops_and_reports_its_buffer(
    websocket_runtime,
):
    socket = ControlledSocket()
    reported, overflowed = [], asyncio.Event()

    def callback(*event):
        reported.append(event)
        if event[1] == 2:
            overflowed.set()

    transport = websocket_runtime.WebSocketTransport(
        socket,
        stream_queue_size=1,
        stream_overflow="drop_oldest",
        on_stream_overflow=callback,
    )
    transport.start_stream_messages()
    async with aclosing(transport):
        for value in (1, 2, 3):
            socket.inbox.put_nowait(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "method": "update",
                        "params": {"streamId": "1", "payload": {"value": value}},
                    }
                )
            )
        await asyncio.wait_for(overflowed.wait(), 1)
        assert transport.dropped_stream_messages == 2
        assert reported == [(None, 1, "transport"), (None, 2, "transport")]
        stream_messages = transport.stream_messages()
        assert (await anext(stream_messages))["params"]["payload"]["value"] == 3
        await stream_messages.aclose()


@pytest.mark.parametrize("borrowed", [False, True])
async def test_close_wakes_consumers_waiting_for_recovery_without_ending_shared_source(
    pool_runtime, borrowed
):
    async with asyncio.timeout(10):
        before = asyncio.all_tasks()
        first = StreamTransport()
        opening = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def factory(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return first
            opening.set()
            await release.wait()
            return StreamTransport()

        source = pool(pool_runtime, factory, reconnect=True)
        core = pool_runtime.WebSocketClientCore(source, close_transport=not borrowed)
        one, two = (
            updates(core, pool_runtime),
            updates(core, pool_runtime),
        )
        a, b = asyncio.create_task(anext(one)), asyncio.create_task(anext(two))
        await first.started.wait()
        while first.opened != 2:
            await asyncio.sleep(0)
        first.drop(pool_runtime)
        await opening.wait()
        a.cancel()
        with pytest.raises(asyncio.CancelledError):
            await a
        await one.aclose()
        await core.aclose()
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(b, 1)
        await two.aclose()
        assert source.closed.done() is not borrowed
        await source.aclose()
        assert not core._hubs
        assert not asyncio.all_tasks() - before


async def test_without_reconnect_stream_failure_is_preserved(pool_runtime):
    async with asyncio.timeout(10):
        transport = StreamTransport()

        async def factory(*args, **kwargs):
            return transport

        source = pool(pool_runtime, factory)
        core = pool_runtime.WebSocketClientCore(source)
        stream = updates(core, pool_runtime)
        call = asyncio.create_task(anext(stream))
        await transport.started.wait()
        transport.drop(pool_runtime)
        with pytest.raises(pool_runtime.WebSocketConnectionLostError):
            await call
        assert not core._hubs
        await stream.aclose()
        await core.aclose()


async def test_ready_consumer_can_drain_immediately_available_adapter_messages(
    pool_runtime,
):
    transport = StreamTransport()
    core = pool_runtime.WebSocketClientCore(transport, stream_queue_size=1)
    async with (
        asyncio.timeout(5),
        aclosing(core),
        updates(core, pool_runtime) as stream,
    ):
        for index in range(500):
            transport.emit(index)
        assert [await anext(stream) for _ in range(500)] == [
            {"value": index} for index in range(500)
        ]
        assert core.dropped_stream_messages == 0
