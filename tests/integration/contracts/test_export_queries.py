from collections.abc import AsyncIterator
from enum import StrEnum
from typing import Annotated, Any

import pytest
from fastapi import Depends, FastAPI, Query

from fastapi_canon import (
    Composition,
    Feature,
    Gate,
    Inject,
    Router,
    WebSocket,
    WebSocketNamespace,
    export_contracts,
    gate,
)
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets import Socket
from fastapi_canon.websockets.errors import ProtocolDefinitionError


class Mode(StrEnum):
    JPEG = "jpeg"
    PNG = "png"


@gate
def supported(mode: Annotated[Mode, Query()] = Mode.JPEG) -> bool:
    return mode in Mode


async def tenant(
    tenant: Annotated[int, Query()],
    trace: Annotated[str | None, Query(include_in_schema=False)] = None,
) -> int:
    return tenant


@pytest.mark.parametrize(
    ("kind", "section"),
    [("stream", "x-canon-binary-streams"), ("socket", "x-canon-sockets")],
)
def test_export_lists_query_inputs_of_gates_and_router_dependencies(
    kind: str, section: str
) -> None:
    router = Router(dependencies=[Depends(tenant)])
    if kind == "stream":

        @router.stream("/{room}/live", requires=supported)
        async def frames(room: str) -> AsyncIterator[bytes]:
            yield room.encode()

    else:

        @router.socket("/{room}/live", requires=supported)
        async def live(room: str, socket: Inject[Socket]) -> None:
            await socket.send(room)

    (endpoint,) = _openrpc(router)[section]
    assert set(endpoint["variables"]) == {"baseUrl", "room"}
    assert endpoint["query"] == {
        "tenant": {"schema": {"type": "integer"}, "required": True},
        "mode": {
            "schema": {
                "title": "Mode",
                "type": "string",
                "enum": ["jpeg", "png"],
                "default": "jpeg",
            },
            "required": False,
        },
    }


def test_export_rejects_one_query_name_with_two_declarations() -> None:
    @gate
    def sized(tenant: Annotated[str, Query()]) -> bool:
        return bool(tenant)

    router = Router(dependencies=[Depends(tenant)])

    @router.stream("/live", requires=sized)
    async def frames() -> AsyncIterator[bytes]:
        yield b"frame"

    with pytest.raises(ConfigurationError, match="Ambiguous query input 'tenant'"):
        _openrpc(router)


def test_export_rejects_a_required_query_that_method_clients_cannot_send() -> None:
    @gate
    def admitted(ticket: Annotated[str, Query()]) -> bool:
        return bool(ticket)

    with pytest.raises(ProtocolDefinitionError, match="requires query input 'ticket'"):
        _openrpc(_calls(supported, admitted))


def test_export_accepts_a_required_query_kept_out_of_the_schema() -> None:
    @gate
    def admitted(ticket: Annotated[str, Query(include_in_schema=False)]) -> bool:
        return bool(ticket)

    (server,) = _openrpc(_calls(supported, admitted))["servers"]
    assert server["url"] == "{baseUrl}/calls"


def _calls(*gates: Gate) -> Router:
    calls = WebSocketNamespace("calls")

    @calls.method()
    async def ping() -> str:
        return "pong"

    router = Router()
    router.include_websocket(WebSocket("/calls", namespaces=[calls], requires=gates))
    return router


def _openrpc(router: Router) -> dict[str, Any]:
    app = Composition(features=[Feature(name="rooms", routers=[router])]).build(
        FastAPI()
    )
    return export_contracts(app, kinds=["openrpc"]).documents["openrpc"]
