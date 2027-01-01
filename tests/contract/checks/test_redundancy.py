from collections.abc import AsyncIterator, Mapping
from typing import Any

from fastapi import FastAPI

from fastapi_canon import (
    Application,
    Feature,
    Inject,
    Router,
    export_contracts,
    inspect_app,
)
from fastapi_canon.error import NotFound, Unavailable
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.webrtc import Peer, Send, WebRTC
from fastapi_canon.websockets import Socket


class Down(Exception):
    pass


class Missing(Exception):
    pass


UNAVAILABLE = Unavailable(Down)
MISSING = NotFound(Missing)
_PEERS: list[Peer] = []


def _router(router: Router, *, shared: str = "/rooms", repeat: bool = True) -> Router:
    raises = [UNAVAILABLE] if repeat else []

    @router.get(shared, raises=raises)
    async def rooms() -> list[str]:
        return []

    @router.post(shared, raises=raises)
    async def create() -> str:
        return ""

    @router.get(f"{shared}/{{room_id}}", raises=[*raises, MISSING])
    async def room(room_id: int) -> str:
        return str(room_id)

    @router.sse.get(f"{shared}/{{room_id}}/events", raises=raises)
    async def events(room_id: int) -> AsyncIterator[int]:
        yield room_id

    @router.socket(f"{shared}/{{room_id}}/chat", raises=raises)
    async def chat(room_id: int, socket: Inject[Socket]) -> None: ...

    @router.webrtc(f"{shared}/{{room_id}}/video", video=Send(), raises=raises)
    async def video(room_id: int) -> AsyncIterator[Peer]:
        for peer in _PEERS:
            yield peer

    @router.ws.method(raises=raises)
    async def rename(name: str) -> None: ...

    @router.mcp.tool(raises=raises)
    async def count() -> int:
        return 0

    return router


def _contracts(router: Router) -> tuple[Mapping[str, Any], list[object]]:
    app = Application(
        features=[Feature(name="rooms", routers=[router])],
        integrations=[Mcp(), WebRTC()],
    ).build(FastAPI())
    tools = [
        (operation.name, [error.code for error in operation.errors])
        for feature in inspect_app(app).features
        for operation in feature.mcp_operations
    ]
    return export_contracts(app).documents, [*tools]


def test_moving_a_shared_path_to_the_prefix_keeps_every_contract() -> None:
    before = _contracts(_router(Router(namespace="rooms")))
    after = _contracts(_router(Router(namespace="rooms", prefix="/rooms"), shared=""))
    assert after == before
    operation = after[0]["openapi"]["paths"]["/rooms"]["get"]
    assert operation["operationId"] == "rooms.rooms"


def test_moving_shared_errors_to_the_router_keeps_every_contract() -> None:
    before = _contracts(_router(Router(namespace="rooms")))
    after = _contracts(
        _router(Router(namespace="rooms", raises=[UNAVAILABLE]), repeat=False)
    )
    assert after == before
    assert after[1] == [("rooms_count", ["down"])]
