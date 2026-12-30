from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

import pytest
from dishka import Provider, Scope, provide
from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Query
from fastapi.security import APIKeyHeader
from fastapi.testclient import TestClient

from fastapi_canon import (
    Application,
    Error,
    Feature,
    Inject,
    Router,
    WebSocket,
    gate,
    permission,
)
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets import Connection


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
    return Application(features=[Feature(name="projects", routers=[router])]).build(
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
    app = Application(features=[feature]).build(FastAPI())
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
        Application(features=[feature])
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
    with TestClient(Application(features=[feature]).build(FastAPI())) as client:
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
    with TestClient(Application(features=[feature]).build(FastAPI())) as client:
        assert client.get("/").json() == "second"


def test_alternatives_only_resolve_dependencies_of_selected_checks() -> None:
    seen: list[str] = []

    def credentials() -> str:
        seen.append("credentials")
        raise HTTPException(403)

    @gate()
    def fallback(token: Annotated[str, Depends(credentials)]) -> bool:
        return bool(token)

    router = Router()

    @router.get("/http", requires=yes | fallback)
    async def read() -> str:
        return "ok"

    @router.sse.get("/events", requires=(no & fallback) | yes)
    async def events() -> AsyncIterator[str]:
        yield "ok"

    @router.get("/denied", requires=no | fallback)
    async def reject() -> None:
        pytest.fail("unreachable handler")

    with TestClient(_app(router)) as client:
        assert client.get("/http").status_code == 200
        assert client.get("/events").status_code == 200
        assert seen == []
        assert client.get("/denied").status_code == 403
        assert seen == ["credentials"]


def test_selected_branch_validates_dependencies_and_honors_overrides() -> None:
    def token(x_token: Annotated[str, Header()]) -> str:
        return x_token

    @gate()
    def valid(value: Annotated[str, Depends(token)]) -> bool:
        return value == "ok"

    router = Router()

    @router.get("/", requires=no | valid)
    async def read() -> str:
        return "ok"

    app = _app(router)
    with TestClient(app) as client:
        assert client.get("/").status_code == 422
        assert client.get("/", headers={"x-token": "ok"}).status_code == 200
        app.dependency_overrides[token] = lambda: "ok"
        assert client.get("/").status_code == 200
    operation = app.openapi()["paths"]["/"]["get"]
    (token_header,) = operation["parameters"]
    assert token_header["name"] == "x-token"
    assert not token_header["required"]
    assert "422" in operation["responses"]


def test_dependency_reads_the_member_of_the_selected_branch() -> None:
    seen: list[str] = []

    def role(project_id: int, member: Inject[Member], service: Inject[Service]) -> str:
        assert project_id == 42
        assert service.member is member
        seen.append(member.name)
        return member.name

    @gate()
    def owner(name: Annotated[str, Depends(role)]) -> bool:
        return name == "second"

    router = Router()

    @router.get("/{project_id}", requires=(first & owner) | (second & owner))
    async def read(member: Inject[Member]) -> str:
        return member.name

    feature = Feature(name="projects", routers=[router], providers=[Services])
    app = Application(features=[feature]).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/42").json() == "second"
    (project,) = app.openapi()["paths"]["/{project_id}"]["get"]["parameters"]
    assert project["in"] == "path"
    assert seen == ["first", "second"]


@gate()
def session(session_id: Annotated[str | None, Cookie()] = None) -> bool:
    return session_id == "active"


def test_session_skips_fallback_header_validation() -> None:
    @gate()
    def by_key(x_api_key: Annotated[int, Header()]) -> bool:
        return x_api_key == 42

    router = Router()

    @router.get("/", requires=session | by_key)
    async def read() -> str:
        return "ok"

    app = _app(router)
    with TestClient(app) as client:
        assert client.get("/").status_code == 422
        assert client.get("/", headers={"x-api-key": "bad"}).status_code == 422
        assert client.get("/", headers={"x-api-key": "42"}).status_code == 200
        client.cookies.set("session_id", "active")
        assert client.get("/").status_code == 200
        assert client.get("/", headers={"x-api-key": "bad"}).status_code == 200
    operation = app.openapi()["paths"]["/"]["get"]
    header = next(p for p in operation["parameters"] if p["in"] == "header")
    assert header["name"] == "x-api-key"
    assert not header["required"]
    assert header["schema"]["type"] == "integer"


def test_nested_dependency_is_checked_when_the_app_is_built() -> None:
    def role(service: Inject[Service]) -> str:
        return service.member.name

    @gate()
    def owner(name: Annotated[str, Depends(role)]) -> bool:
        return name == "owner"

    router = Router()

    @router.get("/", requires=session | owner)
    async def read() -> str:
        return "ok"

    with pytest.raises(ConfigurationError, match="Service"):
        _app(router)


def test_session_skips_api_key_but_keeps_its_openapi_scheme() -> None:
    key = APIKeyHeader(name="X-API-Key", scheme_name="ProjectKey")

    @gate()
    def by_key(value: Annotated[str, Depends(key)]) -> bool:
        return value == "demo"

    router = Router()

    @router.get("/", requires=session | by_key)
    async def read() -> str:
        return "ok"

    app = _app(router)
    with TestClient(app) as client:
        assert (
            client.get("/", headers={"cookie": "session_id=active"}).status_code == 200
        )
        assert client.get("/", headers={"X-API-Key": "demo"}).status_code == 200
    document = app.openapi()
    assert document["paths"]["/"]["get"]["security"] == [{"ProjectKey": []}]
    assert (
        document["components"]["securitySchemes"]["ProjectKey"]["name"] == "X-API-Key"
    )


def test_alternatives_share_equivalent_header_fields() -> None:
    @gate()
    def employee(x_tenant: Annotated[str, Header()]) -> bool:
        return x_tenant == "employee"

    @gate()
    def partner(x_tenant: Annotated[str, Header()]) -> bool:
        return x_tenant == "partner"

    @gate()
    def other(x_tenant: Annotated[str, Header(alias="other")]) -> bool:
        return bool(x_tenant)

    router = Router()

    @router.get("/", requires=employee | partner)
    async def read() -> str:
        return "ok"

    app = _app(router)
    with TestClient(app) as client:
        assert client.get("/", headers={"x-tenant": "partner"}).status_code == 200
        assert client.get("/", headers={"x-tenant": "other"}).status_code == 403
        assert client.get("/").status_code == 422
    (tenant,) = app.openapi()["paths"]["/"]["get"]["parameters"]
    assert tenant["required"]
    with pytest.raises(ConfigurationError, match="x_tenant"):
        _ = employee | other


def test_service_can_use_a_value_local_to_its_branch() -> None:
    @gate()
    def owner(service: Inject[Service]) -> bool:
        return service.member.name == "first"

    router = Router()

    @router.get("/", requires=(first & owner) | no)
    async def read() -> str:
        return "ok"

    feature = Feature(name="projects", routers=[router], providers=[Services])
    with TestClient(Application(features=[feature]).build(FastAPI())) as client:
        assert client.get("/").json() == "ok"


def test_socket_alternative_keeps_connection_with_local_values() -> None:
    observed: list[Connection] = []

    @gate()
    def connected(connection: Inject[Connection]) -> bool:
        observed.append(connection)
        return True

    router = Router(websocket=WebSocket("/ws"))

    @router.ws.method(requires=(first & connected) | no)
    async def read(connection: Inject[Connection]) -> bool:
        return observed == [connection]

    with TestClient(_app(router)) as client, client.websocket_connect("/ws") as socket:
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "read"})
        assert socket.receive_json()["result"] is True


type ClientVersion = Annotated[int, Header()]
type PageNumber = Annotated[int, Query()]


def test_fallback_aliases_are_optional_until_selected() -> None:
    @gate()
    def supported(x_version: ClientVersion, page: PageNumber) -> bool:
        return x_version >= 3 and page > 0

    router = Router()

    @router.get("/skip", requires=yes | supported)
    async def skip() -> str:
        return "ok"

    @router.get("/read", requires=no | supported)
    async def read() -> str:
        return "ok"

    app = _app(router)
    params = app.openapi()["paths"]["/skip"]["get"]["parameters"]
    assert {p["name"]: p["required"] for p in params} == {
        "page": False,
        "x-version": False,
    }
    with TestClient(app) as client:
        assert client.get("/skip").status_code == 200
        assert client.get("/skip?page=bad").status_code == 200
        assert client.get("/read").status_code == 422
        assert client.get("/read?page=1", headers={"x-version": "3"}).status_code == 200


def test_branch_shares_cached_dependencies_only_within_one_evaluation() -> None:
    calls: list[int] = []

    def next_number() -> int:
        calls.append(len(calls) + 1)
        return calls[-1]

    @gate()
    def begin(value: Annotated[int, Depends(next_number)]) -> bool:
        return True

    @gate()
    def end(value: Annotated[int, Depends(next_number)]) -> bool:
        return True

    @gate()
    def fresh(other: Annotated[int, Depends(next_number, use_cache=False)]) -> bool:
        return True

    router = Router()

    @router.get("/", requires=(begin & end & fresh) | no)
    async def read() -> str:
        return "ok"

    with TestClient(_app(router)) as client:
        assert client.get("/").status_code == 200
        assert calls == [1, 2]
        assert client.get("/").status_code == 200
        assert calls == [1, 2, 3, 4]
