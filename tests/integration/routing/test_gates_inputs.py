from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

import pytest
from fastapi import Cookie, Depends, FastAPI, Header, Query
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Gate,
    Inject,
    Router,
    authenticated,
    gate,
)
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets import Socket


class LoginRequired(Exception):
    pass


class Mode(StrEnum):
    JPEG = "jpeg"
    PNG = "png"


@dataclass(frozen=True, slots=True)
class Device:
    token: str


@dataclass(frozen=True, slots=True)
class Relay:
    mode: Mode
    theme: str | None


@dataclass(frozen=True, slots=True)
class Project:
    id: int


login_required = Error(error=LoginRequired, status=401, code="login_required")
relays: list[str] = []


@authenticated(denied=login_required)
async def device(authorization: Annotated[str, Header()]) -> Device:
    if authorization != "secret":
        raise LoginRequired
    return Device(authorization)


@gate(requires=device)
def screencast(
    device: Inject[Device],
    mode: Annotated[Mode, Query()] = Mode.JPEG,
    theme: Annotated[str | None, Cookie()] = None,
) -> Relay:
    relays.append(device.token)
    return Relay(mode, theme)


@gate()
def project(project_id: int) -> Project:
    return Project(project_id)


@gate(requires=project)
def editable(project: Inject[Project]) -> bool:
    return project.id == 7


def test_http_gate_reads_declared_header_query_and_cookie() -> None:
    router = Router(prefix="/recordings", requires=screencast)

    @router.get("")
    async def read(relay: Inject[Relay]) -> tuple[Mode, str | None]:
        return relay.mode, relay.theme

    app = _app(router)
    secret = {"authorization": "secret"}
    with TestClient(app) as client:
        assert client.get("/recordings", headers=secret).json() == ["jpeg", None]
        themed = client.get(
            "/recordings?mode=png", headers={**secret, "cookie": "theme=dark"}
        )
        assert themed.json() == ["png", "dark"]
        denied = client.get("/recordings", headers={"authorization": "other"})
        assert denied.json()["code"] == "login_required"
    parameters = {
        (item["in"], item["name"]): item["required"]
        for item in app.openapi()["paths"]["/recordings"]["get"]["parameters"]
    }
    assert parameters == {
        ("header", "authorization"): True,
        ("query", "mode"): False,
        ("cookie", "theme"): False,
    }


@pytest.mark.parametrize(
    ("path", "headers", "parameter", "source"),
    [
        ("/recordings", {}, "authorization", "header"),
        ("/recordings?mode=gif", {"authorization": "secret"}, "mode", "query"),
        ("/projects/seven", {}, "project_id", "path"),
    ],
)
def test_invalid_gate_input_is_a_validation_problem_before_later_gates(
    path: str, headers: dict[str, str], parameter: str, source: str
) -> None:
    router = Router()

    @router.get("/recordings", requires=screencast)
    async def read() -> None:
        pass

    @router.get("/projects/{project_id}", requires=editable)
    async def edit() -> None:
        pass

    relays.clear()
    with TestClient(_app(router)) as client:
        response = client.get(path, headers=headers)
    assert response.status_code == 422
    assert response.json()["issues"][0]["path"] == [source, parameter]
    assert relays == []


@pytest.mark.parametrize("kind", ["socket", "stream"])
def test_handshake_gate_reads_declared_header_and_query(kind: str) -> None:
    router = Router(prefix="/recordings", requires=screencast)
    if kind == "socket":

        @router.socket("/live")
        async def live(socket: Inject[Socket], relay: Inject[Relay]) -> None:
            await socket.send(relay.mode.encode())

    else:

        @router.stream("/live", media_type="image/png")
        async def frames(relay: Inject[Relay]) -> AsyncIterator[bytes]:
            yield relay.mode.encode()

    secret = {"authorization": "secret"}
    with TestClient(_app(router)) as client:
        with client.websocket_connect(
            "/recordings/live?mode=png", headers=secret
        ) as socket:
            assert socket.receive_bytes() == b"png"
        for path, headers in (
            ("/recordings/live", {}),
            ("/recordings/live?mode=gif", secret),
        ):
            with (
                pytest.raises(WebSocketDenialResponse) as rejected,
                client.websocket_connect(path, headers=headers),
            ):
                pytest.fail("The handshake was accepted")
            assert rejected.value.status_code == 422
            assert rejected.value.json()["code"] == "validation_error"
            assert (
                "secret" not in rejected.value.text and "gif" not in rejected.value.text
            )


@pytest.mark.parametrize(
    ("order", "status", "code"),
    [
        ([device, project], 401, "login_required"),
        ([project, device], 422, "validation_error"),
    ],
)
def test_gate_inputs_are_validated_in_requires_order(
    order: list[Gate], status: int, code: str
) -> None:
    router = Router()

    @router.get("/projects/{project_id}", requires=order)
    async def read() -> None:
        pass

    with TestClient(_app(router)) as client:
        response = client.get("/projects/seven", headers={"authorization": "other"})
    assert (response.status_code, response.json()["code"]) == (status, code)


def test_an_overridden_dependency_replaces_its_gate_inputs() -> None:
    def token(authorization: Annotated[str, Header()]) -> str:
        return authorization

    @gate()
    def permitted(token: Annotated[str, Depends(token)]) -> bool:
        return token == "secret"

    router = Router(requires=permitted)

    @router.get("/recordings")
    async def read() -> str:
        return "ready"

    app = _app(router)
    app.dependency_overrides[token] = lambda: "secret"
    with TestClient(app) as client:
        assert client.get("/recordings").json() == "ready"


def _app(router: Router) -> FastAPI:
    return Composition(features=[Feature(name="recordings", routers=[router])]).build(
        FastAPI()
    )


@dataclass(frozen=True, slots=True)
class Membership:
    permissions: frozenset[str]


@gate()
def member(project_id: int) -> Membership:
    return Membership(frozenset({"read"}) if project_id == 7 else frozenset())


def can(action: str) -> Gate:
    @gate(requires=member)
    def check(membership: Inject[Membership]) -> bool:
        return action in membership.permissions

    return check


def test_factory_binds_action_and_only_exposes_project_id() -> None:
    router = Router(prefix="/projects/{project_id}")

    @router.get("", requires=can("read"))
    async def read() -> None:
        pass

    @router.delete("", requires=can("delete"))
    async def delete() -> None:
        pass

    app = _app(router)
    with TestClient(app) as client:
        assert client.get("/projects/7").status_code == 200
        assert client.delete("/projects/7").status_code == 403
        assert client.get("/projects/8").status_code == 403
    for operation in app.openapi()["paths"]["/projects/{project_id}"].values():
        assert [p["name"] for p in operation["parameters"]] == ["project_id"]
        assert "requestBody" not in operation


def test_gate_and_http_handler_must_agree_on_path_type() -> None:
    router = Router()

    with pytest.raises(ConfigurationError, match="project_id"):

        @router.get("/{project_id}", requires=member)
        async def read(project_id: str) -> str:
            return project_id


def test_gate_alone_provides_the_sse_path_input() -> None:
    router = Router()

    @router.sse.get("/{project_id}", requires=can("read"))
    async def events() -> AsyncIterator[int]:
        yield 1

    app = _app(router)
    with TestClient(app) as client:
        assert client.get("/8").status_code == 403
        assert "canon.complete" in client.get("/7").text
    (param,) = app.openapi()["paths"]["/{project_id}"]["get"]["parameters"]
    assert param["name"] == "project_id"
