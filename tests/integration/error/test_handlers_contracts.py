from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from fastapi_canon import Composition, ErrorOptions, Feature, Router, WebSocket, gate
from fastapi_canon.error import NotFound


class ProjectMissing(Exception):
    pass


missing = NotFound(ProjectMissing, detail="Only for declared operations")


def _application(*, normalize: bool = True) -> FastAPI:
    router = Router()

    @router.get("/declared", raises=[missing])
    def declared() -> None:
        raise ProjectMissing

    @gate()
    def check() -> bool:
        raise ProjectMissing

    @router.get("/other")
    def other() -> None:
        raise ProjectMissing

    @router.sse.get("/events", requires=check)
    async def events() -> AsyncIterator[int]:
        yield 1

    live = Router(namespace="live", websocket=WebSocket("/ws", requires=check))

    @live.ws.method()
    async def ping() -> str:
        return "ok"

    return Composition(
        features=[Feature(name="projects", routers=[router, live])],
        errors=ErrorOptions(include_unhandled_errors=normalize),
    ).build(FastAPI())


def test_error_on_sibling_is_private_for_http_and_stream_admission() -> None:
    with TestClient(_application()) as client:
        assert client.get("/declared").json()["code"] == "project_missing"
        for path in ("/other", "/events"):
            response = client.get(path)
            assert response.status_code == 500
            assert response.json()["code"] == "internal_error"
            assert "Only for declared operations" not in response.text


def test_private_error_respects_unhandled_opt_out() -> None:
    with (
        TestClient(_application(normalize=False)) as client,
        pytest.raises(ProjectMissing),
    ):
        client.get("/other")


def test_handshake_does_not_render_a_sibling_error() -> None:
    with (
        TestClient(_application()) as client,
        pytest.raises(WebSocketDenialResponse) as denied,
        client.websocket_connect("/ws"),
    ):
        pytest.fail("unexpected acceptance")
    assert denied.value.status_code == 500
    assert denied.value.json()["code"] == "internal_error"


def test_reused_route_observes_each_parent_contract() -> None:
    shared = Router(
        generate_unique_id_function=lambda route: route.path.replace("/", "_")
    )

    @shared.get("/project")
    def read() -> None:
        raise ProjectMissing

    first = Router(prefix="/first", raises=[missing], include=[shared])
    second = Router(prefix="/second", include=[shared])
    app = Composition(features=[Feature(name="shared", routers=[first, second])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        assert client.get("/first/project").status_code == 404
        assert client.get("/second/project").status_code == 500
