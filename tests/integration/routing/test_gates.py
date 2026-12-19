from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import pytest
from dishka import Provider, Scope, from_context, provide
from fastapi import Depends, FastAPI, Request
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient

from fastapi_canon import (
    APIRouter,
    Composition,
    Error,
    Feature,
    Inject,
    RouterPolicy,
    authenticated,
    gate,
    inspect_app,
)
from fastapi_canon.errors import ConfigurationError


class LoginRequired(Exception):
    pass


class ReadOnly(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Account:
    name: str


@dataclass(frozen=True, slots=True)
class Renewal:
    name: str


class IdentityProvider(Provider):
    request = from_context(Request, scope=Scope.REQUEST)

    @provide(scope=Scope.REQUEST)
    def account(self, request: Request) -> Account:
        name = request.cookies.get("access")
        if not name:
            raise LoginRequired
        return Account(name)

    @provide(scope=Scope.REQUEST)
    def renewal(self, request: Request) -> Renewal:
        name = request.cookies.get("refresh")
        if not name:
            raise LoginRequired
        return Renewal(name)


login_required = Error(LoginRequired, status=401, code="login_required")
signed_in = authenticated(Account, error=login_required)
CurrentUser = Inject[Account]


class Notes(StrEnum):
    READ = "notes:read"
    DELETE = "notes:delete"


def test_permissions_follow_the_verified_identity_and_nested_gates() -> None:
    checks: list[str] = []

    def permissions(user: Account) -> set[str]:
        checks.append(user.name)
        if user.name == "alice":
            return {Notes.READ, Notes.DELETE}
        return {"notes:read", "notes:delete:any"}

    login = authenticated(Account, error=login_required, permissions=permissions)
    parent = APIRouter(requires=login.permission(Notes.READ))
    child = APIRouter(prefix="/notes")

    @gate(requires=login.permission(Notes.DELETE))
    async def owner(note_id: int) -> bool:
        checks.append("owner")
        return note_id == 1

    @child.delete("/{note_id}", requires=[login.permission("notes:read"), owner])
    async def remove(note_id: int) -> int:
        return note_id

    parent.include_router(child)
    app = Composition(
        features=[Feature(name="notes", providers=[IdentityProvider], routers=[parent])]
    ).build(FastAPI())
    with TestClient(app) as client:
        assert client.delete("/notes/1").status_code == 401
        assert checks == []
        denied = client.delete("/notes/1", headers={"cookie": "access=bob"})
        assert denied.status_code == 403
        assert denied.json()["code"] == "forbidden"
        assert checks == ["bob"]
        alice = {"cookie": "access=alice"}
        assert client.delete("/notes/2", headers=alice).status_code == 403
        assert client.delete("/notes/1", headers=alice).json() == 1
        assert checks == ["bob", "alice", "owner", "alice", "owner"]
    operation = app.openapi()["paths"]["/notes/{note_id}"]["delete"]
    assert operation["x-permissions"] == ["notes:read", "notes:delete"]
    assert {"401", "403"} <= operation["responses"].keys()
    assert [item["name"] for item in operation["parameters"]] == ["note_id"]


def test_single_string_cannot_grant_a_permission_by_substring() -> None:
    login = authenticated(
        Account, error=login_required, permissions=lambda _: "notes:read"
    )
    router = APIRouter(requires=login.permission("read"))

    @router.get("/private")
    async def private() -> str:
        return "secret"

    app = Composition(
        features=[Feature(name="notes", providers=[IdentityProvider], routers=[router])]
    ).build(FastAPI())
    with (
        TestClient(app) as client,
        pytest.raises(ConfigurationError, match="collection"),
    ):
        client.get("/private", headers={"cookie": "access=alice"})


def test_permission_contract_must_match_the_enforced_rule() -> None:
    login = authenticated(Account, error=login_required, permissions=lambda _: [])
    router = APIRouter(requires=login.permission(Notes.READ))

    @router.get("/notes", openapi_extra={"x-permissions": ["notes:delete"]})
    async def notes() -> list[str]:
        return []

    composition = Composition(
        features=[Feature(name="notes", providers=[IdentityProvider], routers=[router])]
    )
    report = composition.check(FastAPI())
    assert any(
        issue.code == "canon.contracts.E001" and "x-permissions" in issue.message
        for issue in report.issues
    )


def test_shared_login_and_separate_refresh_requirements() -> None:
    users = APIRouter(prefix="/users", requires=signed_in)
    sessions = APIRouter(prefix="/sessions", requires=signed_in)
    auth = APIRouter()

    @users.get("/me")
    async def me(user: CurrentUser) -> str:
        return user.name

    @sessions.get("/schema")
    async def schema() -> str:
        return "schema"

    @auth.post("/refresh", requires=authenticated(Renewal, error=login_required))
    async def refresh(user: Inject[Renewal]) -> str:
        return user.name

    app = Composition(
        features=[
            Feature(name="auth", providers=[IdentityProvider], routers=[auth]),
            Feature(name="users", routers=[users]),
            Feature(name="sessions", routers=[sessions]),
        ]
    ).build(FastAPI())
    with TestClient(app) as client:
        access = {"cookie": "access=alice"}
        renewal = {"cookie": "refresh=bob"}
        assert client.get("/users/me", headers=access).json() == "alice"
        assert client.get("/sessions/schema", headers=access).json() == "schema"
        assert client.get("/sessions/schema", headers=renewal).status_code == 401
        assert client.post("/refresh", headers=access).status_code == 401
        assert client.post("/refresh", headers=renewal).json() == "bob"
    operation = app.openapi()["paths"]["/users/me"]["get"]
    assert "parameters" not in operation
    assert "401" in operation["responses"]
    assert "403" not in operation["responses"]
    assert "x-permissions" not in operation


def test_nested_gates_run_in_order_once_with_path_and_injected_values() -> None:
    calls: list[str] = []

    @gate(requires=signed_in)
    def staff(user: CurrentUser) -> bool:
        calls.append("staff")
        return user.name == "alice"

    @gate(requires=staff)
    async def owner(project_id: int, user: CurrentUser) -> bool:
        calls.append("owner")
        return project_id == 7 and user.name == "alice"

    async def audit() -> None:
        calls.append("audit")

    parent = APIRouter(
        requires=staff, policy=RouterPolicy(dependencies=[Depends(audit)])
    )
    child = APIRouter(prefix="/projects")

    @child.delete("/{project_id}", requires=[signed_in, owner])
    async def remove(project_id: int) -> int:
        calls.append("delete")
        return project_id

    parent.include_router(child)
    app = Composition(
        features=[
            Feature(name="projects", providers=[IdentityProvider], routers=[parent])
        ]
    ).build(FastAPI())
    with TestClient(app) as client:
        path = "/projects/7"
        assert client.delete(path).json()["code"] == "login_required"
        assert calls == []
        assert client.delete(path, headers={"cookie": "access=bob"}).status_code == 403
        assert calls == ["staff"]
        calls.clear()
        alice = {"cookie": "access=alice"}
        denied = client.delete("/projects/8", headers=alice)
        assert denied.status_code == 403
        assert denied.json()["code"] == "forbidden"
        assert calls == ["staff", "audit", "owner"]
        calls.clear()
        assert client.delete(path, headers=alice).json() == 7
        assert calls == ["staff", "audit", "owner", "delete"]
    operation = app.openapi()["paths"]["/projects/{project_id}"]["delete"]
    assert {"401", "403"} <= operation["responses"].keys()
    assert [param["name"] for param in operation["parameters"]] == ["project_id"]
    assert {error.code for error in inspect_app(app).operation(remove).errors} == {
        "login_required",
        "forbidden",
    }


def test_stream_admission_rejects_before_the_generator_runs() -> None:
    opened: list[bool] = []

    @gate(requires=signed_in, denied=Error(ReadOnly, status=403, code="read_only"))
    def editor(user: CurrentUser) -> bool:
        return user.name == "editor"

    router = APIRouter()

    @router.get("/events", requires=editor, response_class=EventSourceResponse)
    async def events() -> AsyncIterator[int]:
        opened.append(True)
        yield 1

    app = Composition(
        features=[
            Feature(name="events", providers=[IdentityProvider], routers=[router])
        ]
    ).build(FastAPI())
    with TestClient(app) as client:
        denied = client.get("/events", headers={"cookie": "access=bob"})
        assert denied.status_code == 403
        assert denied.json()["code"] == "read_only"
        assert opened == []
        assert (
            "data: 1" in client.get("/events", headers={"cookie": "access=editor"}).text
        )
    assert "403" in app.openapi()["paths"]["/events"]["get"]["responses"]


@pytest.mark.parametrize("decision", [None, 1, "yes"])
def test_only_literal_true_grants_access(decision: object) -> None:
    @gate
    def allowed() -> Any:
        return decision

    router = APIRouter(requires=allowed)

    @router.get("/restricted")
    async def restricted() -> str:
        return "secret"

    app = Composition(features=[Feature(name="test", routers=[router])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        assert client.get("/restricted").status_code == 403


def test_missing_identity_binding_fails_preflight() -> None:
    router = APIRouter()

    @router.get("/protected")
    async def protected() -> str:
        return "secret"

    composition = Composition(
        features=[Feature(name="users", routers=[router])],
        router_factory=lambda: APIRouter(prefix="/api", requires=signed_in),
    )
    report = composition.check(FastAPI())
    assert any(
        issue.code == "canon.providers.E003" and "Account" in issue.message
        for issue in report.issues
    )
