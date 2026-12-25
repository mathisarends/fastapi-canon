import asyncio
from contextlib import aclosing
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, TypeAdapter

from fastapi_canon import Router
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.testing import InMemorySocketFactory
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websockets import app_for
from tests.unit.websockets.codegen.helpers import auth_session
from tests.unit.websockets.codegen.transport_pool import Clock, Transport, pool


async def test_shared_connect_attempt_survives_one_waiter_cancellation(pool_runtime):
    async with asyncio.timeout(10):
        before = asyncio.all_tasks()
        entered, release = asyncio.Event(), asyncio.Event()
        calls = 0
        transport = Transport()

        async def factory(*args, **kwargs):
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()
            return transport

        source = pool(pool_runtime, factory)
        first = asyncio.create_task(source.get("a"))
        second = asyncio.create_task(source.get("a"))
        await entered.wait()
        first.cancel("one caller cancelled")
        with pytest.raises(asyncio.CancelledError, match="one caller cancelled"):
            await first
        assert not second.done()
        release.set()
        assert await second is transport
        assert calls == 1
        assert source.state == "connected"
        await source.aclose()
        assert not source._connecting
        assert not asyncio.all_tasks() - before


async def stay_connecting(runtime, source, transport, clock):
    return None


async def enter_backoff(runtime, source, transport, clock):
    await source.get("a")
    transport.closed.set_result(
        runtime.WebSocketConnectionLostError(sent=False, close_code=1012)
    )
    await clock.sleeps.get()


@pytest.mark.parametrize(
    ("phase", "prepare", "interrupts_attempt"),
    [("connect", stay_connecting, True), ("backoff", enter_backoff, False)],
    ids=["connect", "backoff"],
)
async def test_close_interrupts_connect_or_backoff_without_later_state_changes(
    pool_runtime, monkeypatch, phase, prepare, interrupts_attempt
):
    async with asyncio.timeout(10):
        before = asyncio.all_tasks()
        clock = Clock(monkeypatch, pool_runtime)
        entered = asyncio.Event()
        exited = asyncio.Event()
        states = []
        count = 0
        transport = Transport()

        async def factory(*args, **kwargs):
            nonlocal count
            count += 1
            if phase == "backoff" and count == 1:
                return transport
            entered.set()
            if phase == "backoff":
                raise pool_runtime.WebSocketConnectError("unavailable")
            try:
                await asyncio.Future()
            finally:
                exited.set()

        source = pool(
            pool_runtime,
            factory,
            reconnect=True,
            on_state_change=lambda *event: states.append(event),
        )
        await prepare(pool_runtime, source, transport, clock)
        waiting = asyncio.create_task(source.get("a"))
        await entered.wait()
        await source.aclose()
        with pytest.raises(pool_runtime.WebSocketConnectionLostError):
            await waiting
        assert source.state == "closed" and await source.closed is None
        assert states[-1][1] == "closed"
        assert not source._connecting
        assert exited.is_set() is interrupts_attempt
        assert ("connected" in [s[1] for s in states]) is not interrupts_attempt
        assert not asyncio.all_tasks() - before


async def test_full_jitter_caps_delay_and_exhaustion_preserves_last_error(
    pool_runtime, monkeypatch
):
    before = asyncio.all_tasks()
    clock = Clock(monkeypatch, pool_runtime)
    states = []
    errors = []
    transport = Transport()
    calls = 0

    async def factory(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return transport
        error = pool_runtime.WebSocketConnectError(f"attempt {calls}")
        errors.append(error)
        raise error

    source = pool(
        pool_runtime,
        factory,
        reconnect=True,
        reconnect_max_attempts=4,
        reconnect_initial_delay_seconds=0.25,
        reconnect_max_delay_seconds=0.5,
        reconnect_random=lambda: 0.5,
        on_state_change=lambda *event: states.append(event),
    )
    await source.get("a")
    transport.closed.set_result(
        pool_runtime.WebSocketConnectionLostError(sent=False, close_code=1001)
    )
    for expected in (0.125, 0.25, 0.25):
        delay, release = await asyncio.wait_for(clock.sleeps.get(), 1)
        assert delay == expected
        assert not source.closed.done()
        release.set()
    last = await asyncio.wait_for(source.closed, 1)
    assert last is errors[-1]
    assert calls == 5
    with pytest.raises(pool_runtime.WebSocketConnectError) as raised:
        await source.get("a")
    assert raised.value is last
    assert [s[1] for s in states] == [
        "connecting",
        "connected",
        "reconnecting",
        "closed",
    ]
    await source.aclose()
    assert not asyncio.all_tasks() - before


@pytest.mark.parametrize("permanent", [True, False])
async def test_initial_failure_is_terminal_and_never_retried(pool_runtime, permanent):
    error = pool_runtime.WebSocketConnectError("initial failure", permanent=permanent)
    calls = 0

    async def factory(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise error

    source = pool(pool_runtime, factory, reconnect=True)
    with pytest.raises(pool_runtime.WebSocketConnectError) as raised:
        await source.get("a")
    assert raised.value is error
    assert await source.closed is error
    assert calls == 1 and source.state == "closed"
    await source.aclose()


async def test_lazy_reconnect_retries_a_transient_first_connection(pool_runtime):
    transport = Transport()
    transient = pool_runtime.WebSocketConnectError("starting")
    states = []
    calls = 0

    async def factory(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls < 3:
            raise transient
        return transport

    source = pool(
        pool_runtime,
        factory,
        reconnect=True,
        lazy=True,
        reconnect_random=lambda: 0,
        on_state_change=lambda *event: states.append(event[1:]),
    )
    async with asyncio.timeout(10):
        assert await source.get("a") is transport
    assert states == [
        ("connecting", None),
        ("reconnecting", transient),
        ("connected", None),
    ]
    await source.aclose()


async def test_lazy_reconnect_stops_at_a_permanent_first_failure(pool_runtime):
    denied = pool_runtime.WebSocketConnectError("denied", permanent=True, status=403)
    calls = 0

    async def factory(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise denied

    source = pool(pool_runtime, factory, reconnect=True, lazy=True)
    with pytest.raises(pool_runtime.WebSocketConnectError) as raised:
        await source.get("a")
    assert raised.value is denied
    assert calls == 1 and source.state == "closed"
    await source.aclose()


async def test_eager_failure_interrupts_other_openers(pool_runtime):
    error = pool_runtime.WebSocketConnectError(
        "unauthorized", permanent=True, status=401
    )
    both, exited = asyncio.Event(), asyncio.Event()

    async def factory(url, **kwargs):
        if url == "a":
            await both.wait()
            raise error
        both.set()
        try:
            await asyncio.Future()
        finally:
            exited.set()

    source = pool_runtime.WebSocketTransportPool(
        endpoints=[
            SimpleNamespace(connection=name, url=name, subprotocols=())
            for name in ("a", "b")
        ],
        transport_factory=factory,
        request_timeout_seconds=None,
    )
    with pytest.raises(pool_runtime.WebSocketConnectError) as raised:
        await asyncio.wait_for(source.open_all(), 1)
    assert raised.value is error and await source.closed is error
    assert exited.is_set() and not source._connecting


async def test_classifier_override_and_callback_failures_preserve_cleanup(
    pool_runtime, monkeypatch, caplog
):
    clock = Clock(monkeypatch, pool_runtime)
    transport = Transport()
    calls = 0

    async def factory(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise pool_runtime.WebSocketConnectError(
                "temporary credentials", permanent=True
            )
        return transport if calls == 1 else Transport()

    def broken_callback(*args):
        raise ValueError("callback failed")

    source = pool(
        pool_runtime,
        factory,
        reconnect=True,
        reconnect_should_retry=lambda error: True,
        reconnect_random=lambda: 0,
        on_state_change=broken_callback,
    )
    await source.get("a")
    transport.closed.set_result(
        pool_runtime.WebSocketConnectionLostError(
            sent=False, close_code=1008, reason="credential_expired"
        )
    )
    delay, release = await asyncio.wait_for(clock.sleeps.get(), 1)
    assert delay == 0
    release.set()
    assert await source.get("a") is not transport
    assert source.state == "connected" and not source.closed.done()
    await source.aclose()
    assert await source.closed is None and not source._connecting
    assert "WebSocket state callback failed" in caplog.text


async def test_zero_reconnect_budget_stops_without_an_attempt(pool_runtime):
    transport = Transport()
    calls = 0

    async def factory(*args, **kwargs):
        nonlocal calls
        calls += 1
        return transport

    source = pool(pool_runtime, factory, reconnect=True, reconnect_max_attempts=0)
    await source.get("a")
    error = pool_runtime.WebSocketConnectionLostError(sent=False, close_code=1001)
    transport.closed.set_result(error)
    assert await source.closed is error and calls == 1
    await source.aclose()


async def test_borrowed_source_stays_open_while_local_client_closed_resolves(
    pool_runtime,
):
    async def factory(*args, **kwargs):
        return Transport()

    source = pool(pool_runtime, factory)
    await source.get("a")
    core = pool_runtime.WebSocketClientCore(source, close_transport=False)
    closed = core.closed
    await core.aclose()
    assert await closed is None
    assert core.state == "closed"
    assert source.state == "connected" and not source.closed.done()
    await source.aclose()


async def test_terminal_server_does_not_replace_other_server_transport(pool_runtime):
    transports = {name: Transport() for name in ("a", "b")}
    calls = []

    async def factory(url, **kwargs):
        calls.append(url)
        return transports[url], 0

    source = pool_runtime.WebSocketTransportPool(
        endpoints=[
            SimpleNamespace(connection=name, url=name, subprotocols=())
            for name in transports
        ],
        transport_factory=factory,
        reconnect=True,
        request_timeout_seconds=None,
    )
    await source.open_all()
    error = pool_runtime.WebSocketConnectionLostError(
        sent=False, close_code=1008, reason="forbidden"
    )
    transports["a"].closed.set_result(error)
    assert await source.closed is error
    assert source.states["a"] == "closed" and source.states["b"] == "connected"
    assert await source.get("b") is transports["b"]
    assert sorted(calls) == ["a", "b"]
    with pytest.raises(TypeError):
        source.states["b"] = "closed"
    await source.aclose()


async def test_request_deadline_bounds_shared_connection_wait_and_wire_work(
    pool_runtime, monkeypatch
):
    async with asyncio.timeout(10):
        clock = Clock(monkeypatch, pool_runtime)
        entered, release, sent, cancelled = (asyncio.Event() for _ in range(4))

        class SlowTransport(Transport):
            async def request(self, method, params=None, *, metadata=None):
                sent.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise

        async def factory(*args, **kwargs):
            entered.set()
            await release.wait()
            return SlowTransport(), 0

        source = pool_runtime.WebSocketTransportPool(
            endpoints=[SimpleNamespace(connection="a", url="a", subprotocols=())],
            transport_factory=factory,
            request_timeout_seconds=5,
        )
        core = pool_runtime.WebSocketClientCore(source)
        route = pool_runtime.WebSocketRouteInfo(
            method="work", connection="a", result_adapter=TypeAdapter(str)
        )
        task = asyncio.create_task(core.request(route))
        await entered.wait()
        duration, total = await clock.timers.get()
        assert duration == 5
        _, attempt = await clock.timers.get()
        release.set()
        await sent.wait()
        total.reschedule(asyncio.get_running_loop().time())
        with pytest.raises(pool_runtime.WebSocketRequestTimeoutError):
            await task
        assert cancelled.is_set()
        with pytest.raises(RuntimeError, match="finished"):
            attempt.reschedule(asyncio.get_running_loop().time())
        await core.aclose()


def accept_next_handshake(factory):
    return None


def reject_next_handshake(factory):
    factory.reject_next(status=401)


async def recovers_with_fresh_headers(client_module, client, factory, states):
    assert (await asyncio.wait_for(states.get(), 1))[1] == "connected"
    assert not client.closed.done()
    assert (await client.greeting.say(name="second")).text == "second"
    assert factory.sockets[1].handshake.headers["Authorization"] == "token 2"


async def closes_on_permanent_rejection(client_module, client, factory, states):
    error = await asyncio.wait_for(client.closed, 1)
    assert isinstance(error, client_module.WebSocketConnectError)
    assert error.permanent and error.status == 401
    assert (await states.get())[1] == "closed"
    assert client.state == "closed"


@pytest.mark.parametrize(
    ("prepare", "settles"),
    [
        (accept_next_handshake, recovers_with_fresh_headers),
        (reject_next_handshake, closes_on_permanent_rejection),
    ],
    ids=["refresh", "reject"],
)
@pytest.mark.parametrize(
    "close",
    [
        pytest.param((1012, "restart"), id="server-restart"),
        pytest.param((1008, "credentials_expired"), id="credentials-expired"),
    ],
)
async def test_proactive_recovery_refreshes_headers_or_surfaces_permanent_rejection(
    client_module,
    prepare,
    settles,
    close,
):
    router = Router(namespace="greeting")

    class Params(BaseModel):
        name: str

    @router.ws.method()
    async def say(params: Params) -> dict[str, str]:
        return {"text": params.name}

    service = ServiceDefinition()
    service.socket("/ws", groups=[group_of(router)])
    states = asyncio.Queue()
    header_calls = 0

    async def headers(context: object):
        nonlocal header_calls
        header_calls += 1
        return {"Authorization": f"token {header_calls}"}

    async with InMemorySocketFactory(app_for(service)) as factory:
        client = await client_module.GreetingClient.connect(
            socket_factory=factory,
            lazy=True,
            reconnect=True,
            request_timeout_seconds=None,
            auth=auth_session(client_module, headers),
            on_state_change=lambda *event: states.put_nowait(event),
        )
        async with aclosing(client):
            assert (await client.greeting.say(name="first")).text == "first"
            assert (await states.get())[1] == "connecting"
            assert (await states.get())[1] == "connected"
            prepare(factory)
            await factory.sockets[0].client_disconnect(*close)
            server, state, error = await asyncio.wait_for(states.get(), 1)
            assert server == client_module.ConnectionName.PRIMARY
            assert state == "reconnecting" and error.close_code == close[0]
            await settles(client_module, client, factory, states)
            assert factory.attempts == 2 and header_calls == 2
