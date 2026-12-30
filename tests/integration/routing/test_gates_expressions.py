from dataclasses import dataclass

import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    WebSocket,
    gate,
    permission,
)
from fastapi_canon.errors import ConfigurationError


@dataclass(frozen=True)
class Member:
    name: str


@dataclass(frozen=True)
class Service:
    member: Member


class Services(Provider):
    service = provide(Service, scope=Scope.REQUEST)


class Missing(Exception):
    pass


missing = Error(error=Missing, status=404, code="missing")


@gate()
def first() -> Member:
    return Member("first")


@gate()
def second() -> Member:
    return Member("second")


@gate()
def yes() -> bool:
    return True


@gate()
def no() -> bool:
    return False


def _app(router: Router) -> FastAPI:
    return Composition(features=[Feature(name="projects", routers=[router])]).build(
        FastAPI()
    )


def test_permission_alternatives_share_one_prerequisite_and_public_input() -> None:
    seen: list[str] = []

    @gate()
    async def member(project_id: int) -> Member:
        seen.append(str(project_id))
        return Member("ada")

    @permission(requires=member)
    def can(action: str, user: Inject[Member]) -> bool:
        seen.append(action)
        return user.name == "ada" and action == "read"

    router = Router()
    access = member & (can("write") | can("read") | can("unused"))

    @router.get("/{project_id}", requires=access)
    async def read(user: Inject[Member]) -> str:
        return user.name

    app = _app(router)
    with TestClient(app) as client:
        assert client.get("/7").json() == "ada"
    assert seen == ["7", "write", "read"]
    (parameter,) = app.openapi()["paths"]["/{project_id}"]["get"]["parameters"]
    assert parameter["name"] == "project_id"


def test_exceptions_do_not_enable_fallback() -> None:
    @gate(raises=[missing])
    def found(project_id: int) -> bool:
        if project_id == 0:
            raise Missing
        return False

    router = Router()

    @router.get("/{project_id}", requires=found | yes)
    async def read() -> str:
        return "ok"

    app = _app(router)
    with TestClient(app) as client:
        assert client.get("/0").json()["code"] == "missing"
        assert client.get("/1").json() == "ok"
    assert "404" in app.openapi()["paths"]["/{project_id}"]["get"]["responses"]


def test_boolean_alternatives_stop_after_success_and_conjunction_after_denial() -> None:
    @gate()
    async def unused() -> bool:
        pytest.fail("unreachable gate")

    router = Router()

    @router.get("/ok", requires=yes | unused)
    async def accept() -> None: ...

    @router.get("/denied", requires=(no & unused) | no)
    async def reject() -> None:
        pytest.fail("denied")

    with TestClient(_app(router)) as client:
        assert client.get("/ok").status_code == 200
        assert client.get("/denied").json()["code"] == "forbidden"


def test_only_guaranteed_values_are_injectable() -> None:
    router = Router()

    @router.get("/", requires=first | yes)
    async def read(user: Inject[Member]) -> str:
        return user.name

    with pytest.raises(ConfigurationError, match="Member"):
        _app(router)


def test_two_sources_on_the_same_path_are_ambiguous() -> None:
    with pytest.raises(ConfigurationError, match="both supply Member"):
        _ = first & second


def test_rejected_branch_cannot_supply_a_service_to_the_next_branch() -> None:
    seen: list[str] = []

    @gate()
    def authorized(service: Inject[Service]) -> bool:
        seen.append(service.member.name)
        return service.member.name == "second"

    router = Router()

    @router.get("/", requires=(first & authorized) | (second & authorized))
    async def read(service: Inject[Service], member: Inject[Member]) -> str:
        assert service.member is member
        return member.name

    feature = Feature(name="projects", routers=[router], providers=[Services])
    app = Composition(features=[feature]).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/").json() == "second"
    assert seen == ["first", "second"]


def test_override_a_branch_predicate() -> None:
    router = Router()

    @router.get("/", requires=(first & no) | second)
    async def read(member: Inject[Member]) -> str:
        return member.name

    feature = Feature(name="projects", routers=[router])
    app = (
        Composition(features=[feature])
        .override(no.returning(value=True))
        .build(FastAPI())
    )
    with TestClient(app) as client:
        assert client.get("/").json() == "first"


def test_socket_alternatives_bind_the_public_input_and_selected_value() -> None:
    @gate()
    def owner(project_id: int, member: Inject[Member]) -> bool:
        return member.name == "first" and project_id == 1

    router = Router(websocket=WebSocket("/ws"))

    @router.ws.method(requires=(first & owner) | second)
    async def read(member: Inject[Member]) -> str:
        return member.name

    with TestClient(_app(router)) as client, client.websocket_connect("/ws") as socket:
        for index, name in [(1, "first"), (2, "second")]:
            socket.send_json(
                {
                    "jsonrpc": "2.0",
                    "id": index,
                    "method": "read",
                    "params": {"project_id": index},
                }
            )
            assert socket.receive_json()["result"] == name


def test_conflicting_alternative_parameters_are_rejected() -> None:
    @gate()
    def by_id(value: int) -> bool:
        return value > 0

    @gate()
    def by_name(value: str) -> bool:
        return bool(value)

    with pytest.raises(ConfigurationError, match="value"):
        _ = by_id | by_name


def test_all_failed_alternatives_use_the_final_denial() -> None:
    class Locked(Exception):
        pass

    locked = Error(error=Locked, status=403, code="locked")

    @gate(denied=locked)
    def denied() -> bool:
        return False

    router = Router()

    @router.get("/", requires=no | denied)
    async def read() -> None:
        pytest.fail("unreachable handler")

    with TestClient(_app(router)) as client:
        assert client.get("/").json()["code"] == "locked"


def test_skipped_branch_does_not_open_a_service() -> None:
    class Resources(Provider):
        @provide(scope=Scope.REQUEST)
        def member(self) -> Member:
            pytest.fail("unreachable service")

    @gate()
    def unused(user: Inject[Member]) -> bool:
        return bool(user.name)

    router = Router()

    @router.get("/", requires=yes | unused)
    async def read() -> None: ...

    feature = Feature(name="skip", routers=[router], providers=[Resources])
    with TestClient(Composition(features=[feature]).build(FastAPI())) as client:
        assert client.get("/").status_code == 200


def test_nested_fallback_does_not_reuse_the_wrong_member() -> None:
    @gate()
    def authorized(service: Inject[Service]) -> bool:
        return service.member.name == "second"

    router = Router()

    @router.get(
        "/", requires=(first & (no | authorized)) | (second & (no | authorized))
    )
    async def read(member: Inject[Member]) -> str:
        return member.name

    feature = Feature(name="projects", routers=[router], providers=[Services])
    with TestClient(Composition(features=[feature]).build(FastAPI())) as client:
        assert client.get("/").json() == "second"
