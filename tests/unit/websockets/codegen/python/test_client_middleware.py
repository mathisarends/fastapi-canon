import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from tests.unit.websockets.codegen.helpers import cancelled_on_exit, released_on_exit
from tests.unit.websockets.codegen.transport_pool import Clock, Transport


def recorder(events, calls, name, *, cleanup=None):
    class Middleware:
        @asynccontextmanager
        async def request(self, call):
            local = object()
            events.append((name, "enter"))
            calls.append(call)
            try:
                yield
            finally:
                assert local is not None
                assert call.outcome is not None
                events.append((name, "exit"))
                if cleanup is not None:
                    raise cleanup

    return Middleware()


def route(runtime, **options):
    return runtime.WebSocketRouteInfo(
        method="work", connection="primary", result_adapter=TypeAdapter(str), **options
    )


ONION_EVENTS = [
    ("outer", "enter"),
    ("inner", "enter"),
    ("inner", "exit"),
    ("outer", "exit"),
]


def onion_client(pool_runtime, failure):
    events, calls = [], []
    errors = {
        "remote": pool_runtime.WebSocketRemoteError(-32000, "domain", "Domain failure"),
        "transport": pool_runtime.WebSocketConnectionLostError(sent=True),
        "acquisition": pool_runtime.WebSocketConnectError("Denied", permanent=True),
    }

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            if failure in ("remote", "transport"):
                raise errors[failure]
            return 42 if failure == "validation" else "ok"

    transport = Adapter()

    async def acquire(server):
        if failure == "acquisition":
            raise errors[failure]
        return transport

    source = SimpleNamespace(get=acquire, close=transport.close)
    middleware = [recorder(events, calls, name) for name in ("outer", "inner")]
    core = pool_runtime.WebSocketClientCore(source, middleware=middleware)
    return SimpleNamespace(
        core=core, events=events, calls=calls, transport=transport, errors=errors
    )


def assert_one_onion_call(onion, transport):
    assert onion.events == ONION_EVENTS
    assert onion.calls[0] is onion.calls[1]
    assert onion.calls[0].attempt == 1 and onion.calls[0].call_id
    assert onion.calls[0].connection == "primary"
    assert onion.calls[0].transport is transport
    assert onion.calls[0].duration >= 0


async def test_onion_records_a_successful_outcome(pool_runtime):
    onion = onion_client(pool_runtime, "success")
    assert await onion.core.request(route(pool_runtime)) == "ok"
    assert onion.calls[0].outcome.result == "ok"
    assert onion.calls[0].outcome.error is None
    assert_one_onion_call(onion, onion.transport)
    await onion.core.close()


async def test_onion_records_response_validation_errors(pool_runtime):
    onion = onion_client(pool_runtime, "validation")
    with pytest.raises(pool_runtime.WebSocketResponseValidationError) as raised:
        await onion.core.request(route(pool_runtime))
    assert onion.calls[0].outcome.error is raised.value
    assert_one_onion_call(onion, onion.transport)
    await onion.core.close()


@pytest.mark.parametrize(
    ("failure", "reaches_transport"),
    [("remote", True), ("transport", True), ("acquisition", False)],
)
async def test_onion_records_the_original_error(
    pool_runtime, failure, reaches_transport
):
    onion = onion_client(pool_runtime, failure)
    with pytest.raises(Exception) as raised:
        await onion.core.request(route(pool_runtime))
    assert raised.value is onion.errors[failure]
    assert onion.calls[0].outcome.error is raised.value
    assert_one_onion_call(onion, onion.transport if reaches_transport else None)
    await onion.core.close()


async def test_retry_attempt_ids_share_one_logical_call(pool_runtime):
    events, calls = [], []
    sent = 0

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            nonlocal sent
            sent += 1
            if sent == 1:
                raise pool_runtime.WebSocketConnectionLostError(sent=False)
            return "ok"

    transport = Adapter()

    async def acquire(server):
        return transport

    source = SimpleNamespace(
        get=acquire, close=transport.close, retry_delay=lambda _: 0
    )
    core = pool_runtime.WebSocketClientCore(
        source,
        middleware=[recorder(events, calls, "metrics")],
        retry_attempts=1,
    )
    assert await core.request(route(pool_runtime)) == "ok"
    assert [call.attempt for call in calls] == [1, 2]
    assert calls[0].call_id == calls[1].call_id
    assert isinstance(calls[0].outcome.error, pool_runtime.WebSocketConnectionLostError)
    assert calls[1].outcome.result == "ok"
    await core.close()


@pytest.mark.parametrize("failure", [True, False])
async def test_cleanup_preserves_existing_error_and_cleanup_only_fault_never_retries(
    pool_runtime, failure, caplog
):
    events, calls = [], []
    original = pool_runtime.WebSocketConnectionLostError(sent=True)
    cleanup = pool_runtime.WebSocketConnectionLostError(sent=False)
    sent = 0

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            nonlocal sent
            sent += 1
            if failure:
                raise original
            return "ok"

    core = pool_runtime.WebSocketClientCore(
        Adapter(),
        middleware=[
            recorder(events, calls, "outer"),
            recorder(events, calls, "inner", cleanup=cleanup),
        ],
        retry_attempts=2,
    )
    with pytest.raises(pool_runtime.WebSocketConnectionLostError) as raised:
        await core.request(route(pool_runtime))
    assert raised.value is (original if failure else cleanup)
    assert calls[0].outcome.error is raised.value
    assert calls[0].outcome.result is None
    assert sent == 1
    assert ("middleware cleanup failed" in caplog.text) == failure
    await core.close()


async def cancel_request(runtime, task, clock):
    task.cancel("caller abort")
    with pytest.raises(asyncio.CancelledError, match="caller abort") as raised:
        await task
    return raised.value


async def expire_request(runtime, task, clock):
    _, waiting = await clock.timers.get()
    waiting.reschedule(asyncio.get_running_loop().time())
    with pytest.raises(runtime.WebSocketRequestTimeoutError) as raised:
        await task
    return raised.value


@pytest.mark.parametrize(
    "abandon", [cancel_request, expire_request], ids=["cancel", "timeout"]
)
async def test_cancel_and_overall_timeout_finalize_pending_acquisition(
    pool_runtime, monkeypatch, abandon
):
    async with asyncio.timeout(10):
        before = asyncio.all_tasks()
        clock = Clock(monkeypatch, pool_runtime)
        entered = asyncio.Event()
        events, calls = [], []

        async def acquire(server):
            entered.set()
            await asyncio.Future()

        async def close():
            pass

        source = SimpleNamespace(get=acquire, close=close, request_timeout=5)
        core = pool_runtime.WebSocketClientCore(
            source, middleware=[recorder(events, calls, "metrics")]
        )
        task = asyncio.create_task(core.request(route(pool_runtime)))
        await entered.wait()
        error = await abandon(pool_runtime, task, clock)
        assert calls[0].outcome.error is error
        assert calls[0].transport is None
        await core.close()
        assert not asyncio.all_tasks() - before


async def test_mutated_params_revalidated_before_send(pool_runtime):
    class Params(BaseModel):
        value: int

    observed, sent = [], []

    class Middleware:
        @asynccontextmanager
        async def request(self, call):
            call.params = {"value": "invalid"}
            try:
                yield
            finally:
                observed.append(call.outcome)

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            sent.append(params)
            return "ok"

    core = pool_runtime.WebSocketClientCore(Adapter(), middleware=[Middleware()])
    method = route(pool_runtime, params_adapter=TypeAdapter(Params))
    with pytest.raises(ValidationError) as raised:
        await core.request(method, params=Params(value=1))
    assert observed[0].error is raised.value
    assert not sent
    await core.close()


async def test_subscription_control_calls_have_scopes(pool_runtime):
    events, calls = [], []
    queue = asyncio.Queue()

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            if method.endswith(".open"):
                queue.put_nowait(
                    {
                        "jsonrpc": "2.0",
                        "method": "updates",
                        "params": {"streamId": "s", "payload": {"value": 1}},
                    }
                )
                return {"streamId": "s"}
            return None

        async def notifications(self):
            while True:
                yield await queue.get()

    core = pool_runtime.WebSocketClientCore(
        Adapter(), middleware=[recorder(events, calls, "metrics")]
    )
    notification = pool_runtime.WebSocketNotificationInfo(
        method="updates",
        message_adapter=TypeAdapter(dict[str, Any]),
        payload_adapter=TypeAdapter(dict[str, Any]),
    )
    stream = core.open_message_stream(notification)
    assert await anext(stream) == {"value": 1}
    await stream.aclose()
    assert [call.route.method for call in calls] == [
        "updates.open",
        "updates.cancel",
    ]
    assert all(call.outcome.error is None for call in calls)
    assert all(call.transport is not None for call in calls)
    await core.close()


async def test_middleware_entry_failure_is_application_error_without_retry(
    pool_runtime, client_module
):
    events, calls = [], []
    error = pool_runtime.WebSocketConnectionLostError(sent=False)
    sent = []

    class Broken:
        @asynccontextmanager
        async def request(self, call):
            raise error
            yield

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            sent.append(method)

    core = pool_runtime.WebSocketClientCore(
        Adapter(),
        middleware=[recorder(events, calls, "outer"), Broken()],
        retry_attempts=2,
    )
    with pytest.raises(pool_runtime.WebSocketConnectionLostError) as raised:
        await core.request(route(pool_runtime))
    assert raised.value is error
    assert calls[0].outcome.error is error
    assert not sent
    assert client_module.WebSocketClientCall is pool_runtime.WebSocketClientCall
    assert (
        client_module.WebSocketClientCallOutcome
        is pool_runtime.WebSocketClientCallOutcome
    )
    assert (
        client_module.WebSocketClientMiddleware
        is pool_runtime.WebSocketClientMiddleware
    )
    await core.close()


@pytest.mark.parametrize("factory", ["constructor", "with_transports", "connect"])
def test_removed_hook_options_are_rejected(client_module, factory):
    client = client_module.GreetingClient
    with pytest.raises(TypeError, match="hooks"):
        if factory == "constructor":
            client(object(), hooks=[])
        elif factory == "with_transports":
            client.with_transports(object(), hooks=[])
        else:
            client.connect(hooks=[])
    removed = (
        "WebSocketClientHook",
        "WebSocketMetadataTransport",
        "WebSocketConnectionClosed",
    )
    assert [name for name in removed if hasattr(client_module, name)] == []
    assert hasattr(client_module, "ClientTransport")


async def test_outcome_success_is_the_validated_result(pool_runtime):
    class Result(BaseModel):
        value: int

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            return {"value": 7}

    events, calls = [], []
    core = pool_runtime.WebSocketClientCore(
        Adapter(), middleware=[recorder(events, calls, "results")]
    )
    result = await core.request(
        pool_runtime.WebSocketRouteInfo(
            "work", TypeAdapter(Result), connection="primary"
        )
    )
    assert isinstance(result, Result)
    assert calls[0].outcome.result is result
    await core.close()


@pytest.mark.parametrize("phase", ["acquisition", "wire", "enter", "exit"])
async def test_close_interrupts_borrowed_requests_and_reports_outcome(
    pool_runtime, phase
):
    started = asyncio.Event()
    events, calls, sent = [], [], []

    async def block():
        started.set()
        await asyncio.Future()

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            sent.append(method)
            if phase == "wire":
                await block()
            return "ok"

    transport = Adapter()

    async def acquire(server):
        if phase == "acquisition":
            await block()
        return transport

    async def close():
        pytest.fail("Borrowed source must remain open")

    class Blocking:
        @asynccontextmanager
        async def request(self, call):
            if phase == "enter":
                await block()
            yield
            if phase == "exit":
                await block()

    core = pool_runtime.WebSocketClientCore(
        SimpleNamespace(get=acquire, close=close),
        close_transport=False,
        middleware=[recorder(events, calls, "metrics"), Blocking()],
    )
    task = asyncio.create_task(core.request(route(pool_runtime)))
    async with cancelled_on_exit(task):
        await asyncio.wait_for(started.wait(), 1)
        await core.close()
        with pytest.raises(pool_runtime.WebSocketConnectionLostError) as raised:
            await asyncio.wait_for(task, 1)
        assert raised.value.sent is (phase in ("wire", "exit"))
        assert calls[0].outcome.error is raised.value
        assert len(sent) == (phase in ("wire", "exit"))
        assert task.cancelling() == 0
        assert not core._active_requests
        assert not transport.closed.done()


async def test_close_preserves_prior_caller_cancellation(pool_runtime):
    async with asyncio.timeout(10):
        started = asyncio.Event()

        async def acquire(server):
            started.set()
            await asyncio.Future()

        core = pool_runtime.WebSocketClientCore(
            SimpleNamespace(get=acquire), close_transport=False
        )
        task = asyncio.create_task(core.request(route(pool_runtime)))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel("caller stopped")
        await core.close()
        with pytest.raises(asyncio.CancelledError, match="caller stopped"):
            await task
        assert not core._active_requests


async def test_close_cannot_send_after_cancellation_resistant_acquisition(pool_runtime):
    started, cancelled, release = (asyncio.Event() for _ in range(3))
    sent = []

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            sent.append(method)
            return "ok"

    transport = Adapter()

    async def acquire(server):
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()
        return transport

    core = pool_runtime.WebSocketClientCore(
        SimpleNamespace(get=acquire), close_transport=False
    )
    task = asyncio.create_task(core.request(route(pool_runtime)))
    async with cancelled_on_exit(task), released_on_exit(release):
        await asyncio.wait_for(started.wait(), 1)
        await core.close()
        await asyncio.wait_for(cancelled.wait(), 1)
        release.set()
        with pytest.raises(pool_runtime.WebSocketConnectionLostError) as raised:
            await asyncio.wait_for(task, 1)
        assert not raised.value.sent
        assert not sent
        assert not core._active_requests


@pytest.mark.parametrize("instrumented", [False, True])
async def test_attempts_validate_params_and_isolate_transport_mutations(
    pool_runtime, instrumented
):
    class Params(BaseModel):
        values: list[int]

    sent = []

    class Adapter(Transport):
        async def request(self, method, params=None, *, metadata=None):
            sent.append(params["values"].copy())
            params["values"].clear()
            if len(sent) == 1:
                raise pool_runtime.WebSocketConnectionLostError(sent=False)
            return "ok"

    transport = Adapter()
    source = SimpleNamespace(
        get=lambda server: asyncio.sleep(0, result=transport),
        close=transport.close,
        retry_delay=lambda _: 0,
    )
    core = pool_runtime.WebSocketClientCore(
        source,
        retry_attempts=1,
        middleware=[recorder([], [], "metrics")] if instrumented else [],
    )
    method = route(pool_runtime, params_adapter=TypeAdapter(Params))
    params = Params(values=[1, 2])
    assert await core.request(method, params=params) == "ok"
    assert sent == [[1, 2], [1, 2]]
    assert params.values == [1, 2]
    await core.close()
