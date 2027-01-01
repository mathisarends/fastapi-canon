import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pydantic import BaseModel, ByteSize, TypeAdapter, ValidationError

from fastapi_canon import Error, Inject, Router
from fastapi_canon.websockets import Limits, Middleware
from fastapi_canon.websockets.envelopes import CallFailure, CallSuccess
from fastapi_canon.websockets.errors import (
    CallErrorCode,
    InvalidParamsError,
    RequestTimeoutError,
)
from fastapi_canon.websockets.server import WebSocketServer
from tests.fixtures.lifetimes import cancelling
from tests.fixtures.websocket_calls import server_for
from tests.unit.websockets.conftest import (
    UNKNOWN_GREETING,
    GreetingMethod,
    GreetingState,
    SayParams,
    greeting_app,
)
from tests.unit.websockets.deadlines import ControlledDeadlines


def _server(handler: GreetingState) -> WebSocketServer:
    return server_for(greeting_app, handler)


@pytest.mark.parametrize("encoded", [False, True])
async def test_deadlines_include_semaphore_wait_and_method_none_disables_default(
    monkeypatch, encoded
):
    async with asyncio.timeout(10):
        clock = ControlledDeadlines(monkeypatch)
        channel = Router(namespace="deadlines")
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        release = asyncio.Event()
        queued_ran = False

        @channel.ws.method()
        async def inherited() -> None:
            entered.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        @channel.ws.method(timeout_seconds=3)
        async def queued() -> None:
            nonlocal queued_ran
            queued_ran = True

        @channel.ws.method(timeout_seconds=None)
        async def unbounded() -> str:
            await release.wait()
            return "ok"

        server = server_for(
            channel,
            limits=Limits(max_concurrency=1, request_timeout_seconds=10),
        )

        async def call(method, request_id):
            raw = {"jsonrpc": "2.0", "method": f"deadlines.{method}", "id": request_id}
            if encoded:
                return json.loads(await server.handle_json(json.dumps(raw)))
            return (await server.handle(raw)).model_dump(mode="json")

        running = asyncio.create_task(call("inherited", 1))
        deadline, first = await clock.next()
        assert 9 < deadline - asyncio.get_running_loop().time() <= 10
        await entered.wait()
        waiting = asyncio.create_task(call("queued", 2))
        deadline, second = await clock.next()
        assert 2 < deadline - asyncio.get_running_loop().time() <= 3
        no_deadline = asyncio.create_task(call("unbounded", 3))
        async with cancelling(running, waiting, no_deadline):
            clock.expire(second)
            response = await asyncio.wait_for(waiting, 1)
            assert response["error"]["data"]["code"] == "request_timeout"
            assert response["error"]["code"] == CallErrorCode.SERVER_ERROR
            assert not queued_ran
            clock.expire(first)
            assert (await running)["error"]["data"]["code"] == "request_timeout"
            assert cancelled.is_set()
            assert clock.created.empty()
            assert not no_deadline.done()
            release.set()
            assert (await no_deadline)["result"] == "ok"


async def test_deadline_cancels_dependency_resolution_and_exits_its_scope(monkeypatch):

    async with asyncio.timeout(10):
        clock = ControlledDeadlines(monkeypatch)
        resolving = asyncio.Event()
        exited = asyncio.Event()

        class Resolver:
            @asynccontextmanager
            async def enter_scope(self):
                try:
                    yield self
                finally:
                    exited.set()

            async def resolve(self, dependency):
                resolving.set()
                await asyncio.Future()

        channel = Router(namespace="dependencies")

        @channel.ws.method(timeout_seconds=2)
        async def work(value: Inject[str]) -> str:
            pytest.fail("Dependency resolution must expire before the handler starts")

        server = server_for(channel, resolver=Resolver())
        task = asyncio.create_task(
            server.handle({"jsonrpc": "2.0", "method": "dependencies.work", "id": 1})
        )
        _, waiting = await clock.next()
        await resolving.wait()
        clock.expire(waiting)
        response = await asyncio.wait_for(task, 1)
        assert response.error.data.code == RequestTimeoutError.code
        assert exited.is_set()


async def test_cancelling_standalone_batch_preserves_outer_cancellation():
    async with asyncio.timeout(10):
        channel = Router(namespace="shutdown")
        started = asyncio.Queue()
        finished = []

        @channel.ws.method()
        async def work() -> None:
            started.put_nowait(None)
            try:
                await asyncio.Future()
            finally:
                finished.append(True)

        server = server_for(channel)
        task = asyncio.create_task(
            server.handle(
                [
                    {"jsonrpc": "2.0", "method": "shutdown.work", "id": request_id}
                    for request_id in (1, 2)
                ]
            )
        )
        await started.get()
        await started.get()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished == [True, True]


async def test_handle_json_maps_deep_nesting_to_parse_error(handler, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="fastapi_canon.websockets")
    response = json.loads(await _server(handler).handle_json("[" * 100_000))
    assert response["id"] is None
    assert response["error"]["code"] == -32700
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_deep_any_params_and_recursive_models_have_controlled_outcomes(caplog):
    caplog.set_level(logging.DEBUG, logger="fastapi_canon.websockets")

    class AnyParams(BaseModel):
        data: dict[str, Any]

    class Tree(BaseModel):
        child: "Tree | None" = None

    channel = Router(namespace="deep")

    @channel.ws.method()
    async def arbitrary(params: AnyParams) -> None: ...

    @channel.ws.method()
    async def recursive(params: Tree) -> None: ...

    nested = {}
    for _ in range(1000):
        nested = {"child": nested}
    server = server_for(channel)
    accepted = await server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "deep.arbitrary",
            "params": {"data": nested},
        }
    )
    rejected = await server.handle(
        {"jsonrpc": "2.0", "id": 2, "method": "deep.recursive", "params": nested}
    )
    assert isinstance(accepted, CallSuccess)
    assert rejected.error.code == CallErrorCode.INVALID_PARAMS
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize(
    "params",
    [
        pytest.param([], id="empty"),
        pytest.param(["M"], id="one-value"),
        pytest.param([1, 2], id="two-values"),
    ],
)
async def test_positional_params_are_invalid_params(handler, params) -> None:
    response = await _server(handler).handle(
        {"jsonrpc": "2.0", "id": 7, "method": GreetingMethod.SAY, "params": params}
    )
    assert response.error.code == CallErrorCode.INVALID_PARAMS
    assert response.id == 7


async def test_a_request_is_answered_with_its_result(
    handler: GreetingState,
) -> None:
    response = await _server(handler).handle(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": GreetingMethod.SAY,
            "params": {"name": "M"},
        }
    )

    assert isinstance(response, CallSuccess)
    assert response.id == 7
    assert response.result is not None
    assert response.result.text == "Hello, M!"


async def test_middleware_receives_request_outcome_and_duration(
    handler: GreetingState,
) -> None:
    class Instrumentation(Middleware):
        def __init__(self) -> None:
            self.requests = []
            self.responses = []

        @asynccontextmanager
        async def request(self, scope):
            self.requests.append(scope.request)
            try:
                yield
            finally:
                self.responses.append(scope)

    instrumentation = Instrumentation()

    server = server_for(
        greeting_app,
        handler,
        middleware=[instrumentation],
    )
    response = await server.handle(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": GreetingMethod.SAY,
            "params": {"name": "M"},
        }
    )

    assert instrumentation.requests[0].method == GreetingMethod.SAY
    assert instrumentation.requests[0].request_id == 7
    assert instrumentation.requests[0].notification is False
    assert instrumentation.responses[0].request is instrumentation.requests[0]
    assert instrumentation.responses[0].outcome.response is response
    assert instrumentation.responses[0].outcome.duration_seconds >= 0


async def test_a_notification_is_served_without_a_response(
    handler: GreetingState,
) -> None:
    response = await _server(handler).handle(
        {"jsonrpc": "2.0", "method": GreetingMethod.SAY, "params": {"name": "M"}}
    )

    assert response is None
    assert handler.greeted == ["M"]


async def test_an_unknown_method_becomes_a_failure(handler: GreetingState) -> None:
    response = await _server(handler).handle(
        {"jsonrpc": "2.0", "id": 1, "method": "greeting.unknown", "params": {}}
    )

    assert isinstance(response, CallFailure)
    assert response.id == 1
    assert response.error.code == CallErrorCode.METHOD_NOT_FOUND


async def test_invalid_params_become_a_failure(handler: GreetingState) -> None:
    response = await _server(handler).handle(
        {"jsonrpc": "2.0", "id": 1, "method": GreetingMethod.SAY, "params": {}}
    )

    assert isinstance(response, CallFailure)
    assert response.error.code == CallErrorCode.INVALID_PARAMS
    assert response.code == "validation_error"
    assert response.model_dump(mode="json")["error"]["data"]["details"]["issues"] == [
        {"code": "required", "path": ["params", "name"], "message": "Field required"}
    ]
    assert "params.name" in response.error.message


def test_invalid_params_hide_texts_filled_with_the_input() -> None:
    with pytest.raises(ValidationError) as invalid:
        TypeAdapter(ByteSize).validate_python("1secret")
    error = InvalidParamsError(invalid.value, params={})

    assert error.details is not None
    assert error.details.model_dump(mode="json")["issues"] == [
        {"path": ["params"], "code": "invalid_value", "message": "Invalid value"}
    ]
    assert "secret" not in error.message


async def test_a_malformed_envelope_becomes_an_invalid_request(
    handler: GreetingState,
) -> None:
    response = await _server(handler).handle({"id": 1, "method": "x"})

    assert isinstance(response, CallFailure)
    assert response.error.code == CallErrorCode.INVALID_REQUEST


async def test_a_declared_error_goes_on_the_wire_as_declared(
    handler: GreetingState,
) -> None:
    response = await _server(handler).handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": GreetingMethod.FORGET,
            "params": {"name": "M"},
        }
    )

    assert isinstance(response, CallFailure)
    assert response.error.code == CallErrorCode.SERVER_ERROR
    assert response.error.message == UNKNOWN_GREETING.title
    assert response.error.data.problem.code == "unknown_greeting"
    assert response.error.data.problem.detail == "Unknown greeting: M"


async def test_unmapped_handler_failures_stay_internal(caplog) -> None:
    server = server_for(broken_app)
    with caplog.at_level(logging.ERROR, logger="fastapi_canon.websockets"):
        response = await server.handle(
            {"jsonrpc": "2.0", "id": 1, "method": "greeting.break"}
        )

    assert isinstance(response, CallFailure)
    assert response.error.code == CallErrorCode.INTERNAL_ERROR
    assert response.error.message == "Internal error"
    assert "WebSocket operation greeting.break failed" in caplog.text
    assert "BreakageError: boom" in caplog.text


async def test_a_non_object_payload_fails_without_an_id(
    handler: GreetingState,
) -> None:
    response = await _server(handler).handle("nonsense")

    assert isinstance(response, CallFailure)
    assert response.id is None


async def test_a_boolean_id_on_a_failed_request_is_not_echoed_back(
    handler: GreetingState,
) -> None:
    response = await _server(handler).handle(
        {"jsonrpc": "2.0", "id": True, "method": "greeting.unknown", "params": {}}
    )

    assert isinstance(response, CallFailure)
    assert response.id is None


@pytest.mark.parametrize("request_id", [True, False, 1.0])
@pytest.mark.parametrize("encoded", [False, True])
async def test_invalid_id_types_cannot_execute_handlers(request_id, encoded):
    channel = Router(namespace="strict")

    @channel.ws.method()
    async def work() -> None:
        pytest.fail("Invalid request IDs must be rejected before execution")

    server = server_for(channel)
    message = {"jsonrpc": "2.0", "method": "strict.work", "id": request_id}
    if encoded:
        response = json.loads(await server.handle_json(json.dumps(message)))
    else:
        response = (await server.handle(message)).model_dump()
    assert response["id"] is None
    assert response["error"]["code"] == -32600


async def test_a_validation_error_in_handler_is_internal(caplog) -> None:
    class NestedParams(BaseModel):
        params: str

    router = Router(namespace="greeting")

    @router.ws.method(name="broken")
    async def broken(params: SayParams) -> None:
        NestedParams.model_validate({"params": 1})

    with caplog.at_level(logging.ERROR, logger="fastapi_canon.websockets"):
        response = await server_for(router).handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "greeting.broken",
                "params": {"name": "M"},
            }
        )

    assert isinstance(response, CallFailure)
    assert response.error.code == CallErrorCode.INTERNAL_ERROR
    assert "ValidationError" in caplog.text


async def test_invalid_handler_result_is_internal(caplog) -> None:
    channel = Router(namespace="result")

    @channel.ws.method()
    async def broken() -> int:
        return "abc"  # type: ignore[return-value]  # Invalid handler result under test.

    with caplog.at_level(logging.ERROR, logger="fastapi_canon.websockets"):
        response = await server_for(channel).handle(
            {"jsonrpc": "2.0", "id": 1, "method": "result.broken"}
        )

    assert isinstance(response, CallFailure)
    assert response.error.code == CallErrorCode.INTERNAL_ERROR
    assert "ValidationError" in caplog.text


async def test_matching_dict_handler_result_is_accepted() -> None:
    class Result(BaseModel):
        value: int

    channel = Router(namespace="result")

    @channel.ws.method()
    async def valid() -> Result:
        return {"value": 3}  # type: ignore[return-value]  # A plain dict validates as Result.

    response = await server_for(channel).handle(
        {"jsonrpc": "2.0", "id": 1, "method": "result.valid"}
    )

    assert isinstance(response, CallSuccess)
    assert response.result.value == 3


async def test_batch_runs_concurrently_with_shared_limit() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    running = 0
    peak = 0
    channel = Router(namespace="batch")

    @channel.ws.method()
    async def wait() -> None:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        if peak == 2:
            started.set()
        await release.wait()
        running -= 1

    server = server_for(channel, limits=Limits(max_concurrency=2))
    batch = [
        {"jsonrpc": "2.0", "id": index, "method": "batch.wait"} for index in range(3)
    ]
    task = asyncio.create_task(server.handle(batch))
    await asyncio.wait_for(started.wait(), 1)
    assert peak == 2
    release.set()
    responses = await asyncio.wait_for(task, 1)
    assert [item.id for item in responses] == [0, 1, 2]


async def test_batch_size_limit_rejects_batch() -> None:
    server = server_for(broken_app, limits=Limits(max_batch_size=0))
    response = await server.handle(
        [{"jsonrpc": "2.0", "id": 1, "method": "greeting.break"}]
    )
    assert isinstance(response, CallFailure)
    assert response.error.code == CallErrorCode.INVALID_REQUEST


@pytest.mark.parametrize(
    "raises",
    [(), (Error(error=LookupError, status=404, code="missing"),)],
    ids=["plain", "unrelated-canon-error"],
)
async def test_internal_failure_has_a_stable_websocket_payload(raises) -> None:
    channel = Router()

    @channel.ws.method(raises=raises)
    async def fail() -> None:
        raise RuntimeError("private")

    async with asyncio.timeout(5):
        response = await server_for(channel).handle(
            {"jsonrpc": "2.0", "id": 1, "method": "fail"}
        )
    assert isinstance(response, CallFailure)
    assert response.error.model_dump(mode="json") == {
        "code": -32603,
        "message": "Internal error",
        "data": {"code": "internal_error", "details": None},
    }


class BreakageError(Exception):
    pass


class BrokenParams(BaseModel):
    pass


broken_router = Router(namespace="greeting")


@broken_router.ws.method(
    name="break", raises=[Error(error=LookupError, status=404, code="missing")]
)
async def fail(params: BrokenParams) -> None:
    raise BreakageError("boom")


broken_app = broken_router
