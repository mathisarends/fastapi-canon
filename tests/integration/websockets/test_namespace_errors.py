import asyncio
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Router,
    WebSocket,
    WebSocketNamespace,
)
from fastapi_canon.contracts import export_contracts
from fastapi_canon.errors import ErrorConfigurationError
from fastapi_canon.websockets.testing import CallFailed, WebSocketTestClient


class Missing(Exception):
    pass


class Locked(Exception):
    pass


MISSING = Error(error=Missing, status=404, code="missing")
LOCKED = Error(error=Locked, status=409, code="locked")


@pytest.fixture
def tasks() -> WebSocketNamespace:
    namespace = WebSocketNamespace("tasks")
    admin = namespace.namespace("admin")

    @namespace.method
    async def read() -> None:
        raise Missing()

    @admin.method
    async def purge() -> None:
        raise Missing()

    @namespace.stream
    async def events() -> AsyncIterator[int]:
        raise Missing()
        yield 1

    return namespace


def _compose(router: Router) -> FastAPI:
    return Composition(features=[Feature(name="tasks", routers=[router])]).build(
        FastAPI()
    )


def _mount(*sockets: WebSocket) -> FastAPI:
    router = Router()
    for socket in sockets:
        router.include_websocket(socket)
    return _compose(router)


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
async def test_included_namespaces_answer_with_the_errors_of_the_socket(
    tasks: WebSocketNamespace, method: str
) -> None:
    app = _mount(WebSocket("/rpc", namespaces=[tasks], raises=[MISSING]))
    assert await _failure(app, "/rpc", method) == "missing"


async def test_included_streams_end_with_the_errors_of_the_socket(
    tasks: WebSocketNamespace,
) -> None:
    app = _mount(WebSocket("/rpc", namespaces=[tasks], raises=[MISSING]))
    async with (
        asyncio.timeout(5),
        app.router.lifespan_context(app),
        WebSocketTestClient(app, "/rpc") as client,
    ):
        await client.request("tasks.events.open")
        _, ended = await client.next_notification()
    assert ended["error"]["data"]["problem"]["code"] == "missing"


def test_the_contract_lists_the_errors_of_the_socket_for_included_namespaces(
    tasks: WebSocketNamespace,
) -> None:
    app = _mount(WebSocket("/rpc", namespaces=[tasks], raises=[MISSING]))
    document = export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
    operations = [*document["methods"], *document["x-rpc-streams"]]
    assert {
        operation["name"]: [error["x-canon-code"] for error in operation["errors"]]
        for operation in operations
    } == {
        "tasks.read": ["missing"],
        "tasks.admin.purge": ["missing"],
        "tasks.events": ["missing"],
    }


async def test_a_reused_namespace_keeps_the_errors_of_each_socket_apart(
    tasks: WebSocketNamespace,
) -> None:
    app = _mount(
        WebSocket("/declared", namespaces=[tasks], raises=[MISSING]),
        WebSocket("/other", namespaces=[tasks], raises=[LOCKED]),
    )
    assert await _failure(app, "/declared", "tasks.read") == "missing"
    assert await _failure(app, "/other", "tasks.read") == "internal_error"
    assert tasks.raises == ()


async def test_router_errors_do_not_reach_the_methods_of_a_socket(
    tasks: WebSocketNamespace,
) -> None:
    router = Router(raises=[MISSING])
    router.include_websocket(WebSocket("/rpc", namespaces=[tasks]))
    assert await _failure(_compose(router), "/rpc", "tasks.read") == "internal_error"


@pytest.mark.parametrize("declared_on", ["namespace", "method"])
def test_a_second_error_for_an_exception_of_the_socket_is_rejected(
    declared_on: str,
) -> None:
    gone = Error(error=Missing, status=410, code="gone")
    namespace = WebSocketNamespace(
        "tasks", raises=[gone] if declared_on == "namespace" else []
    )

    @namespace.method(raises=[gone])
    async def read() -> None: ...

    with pytest.raises(ErrorConfigurationError, match=r"Missing.*missing.*gone"):
        _mount(WebSocket("/rpc", namespaces=[namespace], raises=[MISSING]))
