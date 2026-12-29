from collections.abc import AsyncIterator, Sequence

import pytest
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Composition,
    Feature,
    Router,
    WebSocket,
    export_contracts,
    public,
)
from fastapi_canon.contracts import ContractSelection
from fastapi_canon.websockets.errors import ProtocolDefinitionError


class Message(BaseModel):
    text: str


def media_router() -> Router:
    router = Router(requires=public, namespace="media")

    @router.socket("/chat")
    async def chat(message: Message) -> Message:
        return message

    @router.stream("/preview", media_type="image/jpeg")
    async def preview() -> AsyncIterator[bytes]:
        yield b"frame"

    return router


def shared_router() -> Router:
    router = Router(requires=public, namespace="shared")

    @router.ws.method()
    async def ping() -> str:
        return "pong"

    return router


def owned_router(websocket: WebSocket) -> Router:
    router = Router(namespace="owned", websocket=websocket)

    @router.ws.method(requires=public)
    async def ping() -> str:
        return "pong"

    return router


def build(routers: Sequence[APIRouter], websocket: WebSocket | None) -> FastAPI:
    feature = Feature(name="media", routers=routers)
    return Composition(
        features=[feature],
        websocket=websocket,
        router_factory=lambda: Router(requires=public),
    ).build(FastAPI())


def exported_version(app: FastAPI, *, paths: tuple[str, ...] | None = None) -> str:
    selection = None if paths is None else ContractSelection(paths=paths)
    document = export_contracts(app, kinds=("openrpc",), selection=selection).openrpc
    assert document is not None
    return document["info"]["version"]


def test_endpoints_use_the_version_of_the_application_connection() -> None:
    routers = [shared_router(), media_router(), owned_router(WebSocket("/owned"))]

    app = build(routers, WebSocket(version=2))

    assert exported_version(app) == "2.0.0"


def test_application_version_applies_without_shared_operations() -> None:
    app = build([media_router()], WebSocket(version=2))

    assert exported_version(app) == "2.0.0"


def test_selected_socket_keeps_the_application_version() -> None:
    app = build([shared_router(), media_router()], WebSocket(version=2))

    assert exported_version(app, paths=("/chat",)) == "2.0.0"


@pytest.mark.parametrize("websocket", [None, WebSocket()])
def test_only_stated_version_applies_without_an_application_version(
    websocket: WebSocket | None,
) -> None:
    owned = owned_router(WebSocket("/owned", version=3))

    app = build([shared_router(), media_router(), owned], websocket)

    assert exported_version(app) == "3.0.0"


def test_version_defaults_to_one() -> None:
    app = build([shared_router(), media_router()], None)

    assert exported_version(app) == "1.0.0"


def test_different_stated_versions_fail_with_their_paths() -> None:
    owned = owned_router(WebSocket("/owned", version=1))
    app = build([media_router(), owned], WebSocket(version=2))

    with pytest.raises(
        ProtocolDefinitionError,
        match="different contract versions: 1 at '/owned', 2 at '/",
    ):
        export_contracts(app)


def test_invalid_contract_version_is_rejected() -> None:
    with pytest.raises(ProtocolDefinitionError, match="contract version must be"):
        WebSocket(version=0)
