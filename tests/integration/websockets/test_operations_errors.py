import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from fastapi import FastAPI

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Router,
    WebSocket,
    export_contracts,
    gate,
    inspect_app,
    public,
)
from fastapi_canon.errors import ConfigurationError, ErrorConfigurationError
from fastapi_canon.testing import WebSocketTestClient
from fastapi_canon.websockets.testing import CallFailed, SocketClosed


class Missing(Exception):
    pass


class Locked(Exception):
    pass


MISSING = Error(error=Missing, status=404, code="missing")
LOCKED = Error(error=Locked, status=409, code="locked")


def _tasks(socket: WebSocket, raises: Sequence[Error[Any]] = ()) -> Router:
    admin = Router(requires=public, namespace="tasks.admin")
    tasks = Router(namespace="tasks", requires=public, raises=raises, websocket=socket)

    @tasks.ws.method(requires=public)
    async def read() -> None:
        raise Missing

    @admin.ws.method()
    async def purge() -> None:
        raise Missing

    @tasks.ws.stream(requires=public)
    async def events() -> AsyncIterator[int]:
        raise Missing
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
        websocket=WebSocket("/ws", requires=public, raises=[MISSING]),
    )

    @tasks.ws.method(requires=public, raises=[gone])
    async def read() -> None: ...

    with pytest.raises(ErrorConfigurationError, match=r"Missing.*missing.*gone"):
        _compose(tasks)


def _operations(*, owned: bool = False) -> Router:
    router = Router(
        namespace="tasks",
        websocket=WebSocket("/ws") if owned else None,
    )

    @router.ws.method(requires=public, raises=[LOCKED])
    async def read() -> None:
        raise Missing

    @router.ws.stream(requires=public, raises=[LOCKED])
    async def events() -> AsyncIterator[int]:
        raise Missing
        yield 1

    @router.socket("/messages", raises=[LOCKED])
    async def echo(message: str) -> str:
        raise Missing

    @router.stream("/frames", raises=[LOCKED])
    async def download() -> AsyncIterator[bytes]:
        raise Missing
        yield b""

    return router


def _inherited(router: Router, *, root: bool) -> FastAPI:
    parent = Router(raises=[] if root else [MISSING], include=[router])
    feature = Feature(name="tasks", routers=[parent])
    return Composition(
        features=[feature],
        router_factory=lambda: Router(
            requires=public, raises=[MISSING] if root else []
        ),
    ).build(FastAPI())


@pytest.mark.parametrize("root", [False, True])
@pytest.mark.parametrize("path", ["/messages", "/frames"])
async def test_frame_handlers_close_with_inherited_errors(
    root: bool, path: str
) -> None:
    app = _inherited(_operations(), root=root)
    async with (
        asyncio.timeout(5),
        app.router.lifespan_context(app),
        WebSocketTestClient(app, path) as client,
    ):
        if path == "/messages":
            await client.send_message('"read"')
        with pytest.raises(SocketClosed, match="missing"):
            if path == "/messages":
                await client.next_message()
            else:
                await client.next_frame()


@pytest.mark.parametrize("owned", [True, False])
async def test_methods_and_subscriptions_use_root_errors(owned: bool) -> None:
    app = _inherited(_operations(owned=owned), root=True)
    assert await _failure(app, "/ws", "tasks.read") == "missing"
    async with (
        asyncio.timeout(5),
        app.router.lifespan_context(app),
        WebSocketTestClient(app, "/ws") as client,
    ):
        await client.request("tasks.events.open")
        _, ended = await client.next_notification()
    assert ended["error"]["data"]["problem"]["code"] == "missing"


@pytest.mark.parametrize("root", [True, False])
def test_openrpc_and_inspection_list_inherited_and_local_errors(root: bool) -> None:
    app = _inherited(_operations(), root=root)
    document = export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
    for key in ("x-canon-sockets", "x-canon-binary-streams"):
        (binding,) = document[key]
        assert [close["reason"] for close in binding["closes"]] == ["missing", "locked"]
    for key in ("methods", "x-canon-streams"):
        (operation,) = document[key]
        assert [error["x-canon-code"] for error in operation["errors"]] == [
            "missing",
            "locked",
        ]
    operations = inspect_app(app).features[0].websocket_operations
    assert {
        op.operation_id: tuple(error.code for error in op.errors) for op in operations
    } == dict.fromkeys(
        ("tasks.read", "tasks.events", "tasks.echo", "tasks.download"),
        ("missing", "locked"),
    )


@pytest.mark.parametrize("root", [False, True])
async def test_inherited_errors_do_not_leak_between_apps_using_the_same_path(
    root: bool,
) -> None:
    child = _operations(owned=True)
    protected = _inherited(child, root=root)
    other = _compose(Router(requires=public, include=[child]))
    assert await _failure(protected, "/ws", "tasks.read") == "missing"
    assert await _failure(other, "/ws", "tasks.read") == "internal_error"
    assert await _failure(protected, "/ws", "tasks.read") == "missing"


@pytest.mark.parametrize("inherited", [True, False])
@pytest.mark.parametrize("binary", [True, False])
def test_overlong_close_codes_are_rejected_before_serving(
    inherited: bool, binary: bool
) -> None:
    error = Error(error=Missing, status=404, code="a" * 124)
    router = Router(requires=public, namespace="tasks")
    errors = [] if inherited else [error]

    async def echo(message: str) -> str:
        raise Missing

    async def frames() -> AsyncIterator[bytes]:
        raise Missing
        yield b""

    with pytest.raises(ConfigurationError, match="123 UTF-8 bytes"):
        if binary:
            router.stream("/frames", raises=errors)(frames)
        else:
            router.socket("/echo", raises=errors)(echo)
        _compose(Router(raises=[error] if inherited else [], include=[router]))


def test_close_code_limit_only_applies_to_frame_handlers() -> None:
    boundary = Error(error=Missing, status=404, code="a" * 123)
    long = Error(error=Locked, status=409, code="b" * 124)
    router = Router(requires=public, namespace="tasks", websocket=WebSocket("/ws"))

    @router.socket("/echo", raises=[boundary])
    async def echo(message: str) -> str:
        raise Missing

    @router.ws.method(requires=public, raises=[long])
    async def read() -> None:
        raise Locked

    document = export_contracts(_compose(router), kinds=["openrpc"]).documents[
        "openrpc"
    ]
    assert document["x-canon-sockets"][0]["closes"][0]["reason"] == boundary.code
    assert document["methods"][0]["errors"][0]["x-canon-code"] == long.code


def test_router_gate_errors_are_only_declared_for_the_handshake() -> None:
    @gate(raises=[MISSING])
    def allowed() -> bool:
        return True

    app = _compose(Router(requires=allowed, include=[_operations(owned=True)]))
    document = export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
    (binding,) = document["x-canon-sockets"]
    assert {item["code"] for item in binding["x-canon-handshake-errors"]} >= {"missing"}
    assert [close["reason"] for close in binding["closes"]] == ["locked"]
    assert [e["x-canon-code"] for e in document["methods"][0]["errors"]] == ["locked"]
