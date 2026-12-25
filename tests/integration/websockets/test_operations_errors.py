import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from fastapi import FastAPI

from fastapi_canon import Composition, Error, Feature, Router, WebSocket
from fastapi_canon.contracts import export_contracts
from fastapi_canon.errors import ErrorConfigurationError
from fastapi_canon.websockets.testing import CallFailed, WebSocketTestClient


class Missing(Exception):
    pass


class Locked(Exception):
    pass


MISSING = Error(error=Missing, status=404, code="missing")
LOCKED = Error(error=Locked, status=409, code="locked")


def _tasks(socket: WebSocket, raises: Sequence[Error[Any]] = ()) -> Router:
    admin = Router(namespace="tasks.admin")
    tasks = Router(namespace="tasks", raises=raises, websocket=socket)

    @tasks.ws.method()
    async def read() -> None:
        raise Missing()

    @admin.ws.method()
    async def purge() -> None:
        raise Missing()

    @tasks.ws.stream()
    async def events() -> AsyncIterator[int]:
        raise Missing()
        yield 1

    tasks.include_router(admin)
    return tasks


def _compose(*routers: Router) -> FastAPI:
    return Composition(features=[Feature(name="tasks", routers=routers)]).build(
        FastAPI()
    )


async def _failure(app: FastAPI, path: str, method: str) -> str:
    async with (
        asyncio.timeout(5),
        app.router.lifespan_context(app),
        WebSocketTestClient(app, path) as client,
    ):
        with pytest.raises(CallFailed) as failure:
            await client.request(method)
    return failure.value.code


@pytest.mark.parametrize("method", ["tasks.read", "tasks.admin.purge"])
async def test_operations_answer_with_the_errors_of_the_socket(method: str) -> None:
    app = _compose(_tasks(WebSocket("/ws", raises=[MISSING])))
    assert await _failure(app, "/ws", method) == "missing"


async def test_streams_end_with_the_errors_of_the_socket() -> None:
    app = _compose(_tasks(WebSocket("/ws", raises=[MISSING])))
    async with (
        asyncio.timeout(5),
        app.router.lifespan_context(app),
        WebSocketTestClient(app, "/ws") as client,
    ):
        await client.request("tasks.events.open")
        _, ended = await client.next_notification()
    assert ended["error"]["data"]["problem"]["code"] == "missing"


def test_the_contract_lists_the_errors_of_the_socket_for_its_operations() -> None:
    app = _compose(_tasks(WebSocket("/ws", raises=[MISSING])))
    document = export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
    operations = [*document["methods"], *document["x-canon-streams"]]
    assert {
        operation["name"]: [error["x-canon-code"] for error in operation["errors"]]
        for operation in operations
    } == {
        "tasks.read": ["missing"],
        "tasks.admin.purge": ["missing"],
        "tasks.events": ["missing"],
    }


async def test_sockets_with_the_same_namespace_keep_their_errors_apart() -> None:
    app = _compose(
        _tasks(WebSocket("/declared", raises=[MISSING])),
        _tasks(WebSocket("/other", raises=[LOCKED])),
    )
    assert await _failure(app, "/declared", "tasks.read") == "missing"
    assert await _failure(app, "/other", "tasks.read") == "internal_error"


@pytest.mark.parametrize("method", ["tasks.read", "tasks.admin.purge"])
async def test_router_errors_reach_the_operations_of_its_socket(method: str) -> None:
    app = _compose(_tasks(WebSocket("/ws"), raises=[MISSING]))
    assert await _failure(app, "/ws", method) == "missing"


@pytest.mark.parametrize("declared_on", ["router", "method"])
def test_a_second_error_for_an_exception_of_the_socket_is_rejected(
    declared_on: str,
) -> None:
    gone = Error(error=Missing, status=410, code="gone")
    tasks = Router(
        namespace="tasks",
        raises=[gone] if declared_on == "router" else [],
        websocket=WebSocket("/ws", raises=[MISSING]),
    )

    @tasks.ws.method(raises=[gone])
    async def read() -> None: ...

    with pytest.raises(ErrorConfigurationError, match=r"Missing.*missing.*gone"):
        _compose(tasks)
