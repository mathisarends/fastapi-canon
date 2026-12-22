import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

import pytest
from dishka import Provider, Scope, provide
from fastapi import Depends, FastAPI, HTTPException, WebSocketException
from fastapi import WebSocket as FastAPIWebSocket
from pydantic import BaseModel

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    WebSocket,
    WebSocketNamespace,
    authenticated,
    gate,
)
from fastapi_canon.websockets.testing import (
    CallFailed,
    HandshakeRejected,
    WebSocketTestClient,
)
from tests.fixtures.websockets import app_with


class Missing(Exception):
    pass


class SignInRequired(Exception):
    pass


class ReadParams(BaseModel):
    fail: bool = False


class Echo(BaseModel):
    value: str


@dataclass(frozen=True)
class Resource:
    value: str


class Resources(Provider):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events

    @provide(scope=Scope.SESSION)
    async def resource(self) -> AsyncIterator[Resource]:
        self.events.append("opened")
        try:
            yield Resource("resolved")
        finally:
            self.events.append("closed")


@pytest.mark.parametrize("mounted", [False, True])
async def test_composed_asgi_client_runs_auth_di_errors_and_cleanup(
    mounted: bool,
) -> None:
    events: list[str] = []
    missing = Error(error=Missing, status=404, code="missing", title="Missing")

    async def admitted() -> int:
        return 7

    @authenticated(error=Error(error=SignInRequired, status=401, code="sign_in"))
    async def authenticate(
        socket: FastAPIWebSocket, admission: Annotated[int, Depends(admitted)]
    ) -> str:
        if socket.headers.get("authorization") != "Bearer test":
            raise WebSocketException(1008, "denied")
        events.append(socket.query_params["client"])
        return f"owner-{admission}"

    channel = WebSocketNamespace("items")

    @channel.method(raises=[missing])
    async def read(params: ReadParams, resource: Inject[Resource]) -> str:
        if params.fail:
            raise Missing()
        return resource.value

    @channel.method
    async def role(owner: Inject[str]) -> str:
        return owner

    router = Router(prefix="/api")
    endpoint = WebSocket("/rpc", namespaces=[channel], requires=authenticate)
    router.include_websocket(endpoint)
    app = Composition(
        features=[
            Feature(name="items", routers=[router], providers=[Resources(events)])
        ]
    ).build(FastAPI())
    target = FastAPI() if mounted else app
    if mounted:
        target.mount("/service", app)
    path = ("/service" if mounted else "") + "/api/rpc?client=integration"
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        async with WebSocketTestClient(
            target, path, headers={"authorization": "Bearer test"}
        ) as client:
            assert await client.request("items.read") == "resolved"
            assert await client.request("items.role") == "owner-7"
            with pytest.raises(CallFailed) as failure:
                await client.request("items.read", {"fail": True})
            assert failure.value.problem is not None
            assert failure.value.problem.code == "missing"
        assert events == ["integration", "opened", "closed"]
        with pytest.raises(HandshakeRejected) as denied:
            async with WebSocketTestClient(target, path):
                pytest.fail("The handshake was accepted")
        assert (denied.value.close_code, denied.value.reason) == (1008, "denied")
        assert events == ["integration", "opened", "closed"]


async def test_binary_stream_and_raw_socket_use_the_registered_routes() -> None:
    router = Router(prefix="/api")

    @router.stream("/{item_id}/frames")
    async def frames(item_id: int) -> AsyncIterator[bytes]:
        yield str(item_id).encode()

    @router.socket("/echo")
    async def echo(message: Echo) -> Echo:
        return message

    app = app_with(router)
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        async with WebSocketTestClient(app, "/api/7/frames") as stream:
            assert await stream.next_frame() == b"7"
        async with WebSocketTestClient(app, "/api/echo") as socket:
            await socket.send_message('{"value":"echo"}')
            assert await socket.next_message() == '{"value":"echo"}'


async def test_http_handshake_denial_keeps_the_production_status_and_body() -> None:
    @gate
    async def deny() -> bool:
        raise HTTPException(401, "sign in")

    router = Router()
    router.include_websocket(WebSocket("/rpc", namespaces=[], requires=deny))
    app = app_with(router)

    async with asyncio.timeout(5), app.router.lifespan_context(app):
        with pytest.raises(HandshakeRejected) as denied:
            async with WebSocketTestClient(app, "/rpc"):
                pytest.fail("The handshake was accepted")
    assert denied.value.status_code == 401
    assert denied.value.reason == "http_401"
    assert denied.value.problem is not None
    assert denied.value.problem.detail == "sign in"


async def test_rpc_error_propagates_through_the_application_lifespan() -> None:
    channel = WebSocketNamespace("items")
    missing = Error(error=Missing, status=404, code="missing", title="Missing")

    @channel.method(raises=[missing])
    async def read() -> str:
        raise Missing()

    router = Router()
    socket = WebSocket("/rpc", namespaces=[channel])
    router.include_websocket(socket)
    app = app_with(router)
    with pytest.raises(CallFailed) as caught:
        async with (
            asyncio.timeout(5),
            app.router.lifespan_context(app),
            WebSocketTestClient(app, "/rpc") as client,
        ):
            await client.request("items.read")
    assert caught.value.code == "missing"
    assert caught.value.problem is not None
    assert caught.value.problem.status is None


async def test_asgi_application_failure_ends_the_handshake() -> None:
    @gate
    async def broken() -> bool:
        raise RuntimeError("broken admission")

    router = Router()
    router.include_websocket(WebSocket("/rpc", namespaces=[], requires=broken))
    app = app_with(router)
    async with asyncio.timeout(5), app.router.lifespan_context(app):
        with pytest.raises(RuntimeError, match="broken admission"):
            async with WebSocketTestClient(app, "/rpc"):
                pytest.fail("The handshake was accepted")
