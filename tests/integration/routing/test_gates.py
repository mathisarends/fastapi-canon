import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from dishka import AsyncContainer, Provider, Scope, provide
from dishka.exceptions import NoContextValueError
from fastapi import Depends, FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from starlette.requests import HTTPConnection

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    Scoped,
    authenticated,
    gate,
    inspect_app,
    public as public_access,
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


login_required = Error(error=LoginRequired, status=401, code="login_required")


@authenticated(denied=login_required)
async def signed_in(request: Request) -> Account:
    name = request.cookies.get("access")
    if not name:
        raise LoginRequired
    return Account(name)


@authenticated(denied=login_required)
def refresh_token(request: Request) -> Renewal:
    name = request.cookies.get("refresh")
    if not name:
        raise LoginRequired
    return Renewal(name)


CurrentUser = Inject[Account]


def test_shared_login_and_separate_refresh_requirements() -> None:
    users = Router(prefix="/users", requires=signed_in)
    sessions = Router(prefix="/sessions", requires=signed_in)
    auth = Router()

    @users.get("/me")
    async def me(user: CurrentUser) -> str:
        return user.name

    @sessions.get("/schema")
    async def schema() -> str:
        return "schema"

    @auth.post("/refresh", requires=refresh_token)
    async def refresh(user: Inject[Renewal]) -> str:
        return user.name

    app = Composition(
        features=[
            Feature(name="auth", routers=[auth]),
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

    parent = Router(requires=staff, dependencies=[Depends(audit)])
    child = Router(prefix="/projects")

    @child.delete("/{project_id}", requires=[signed_in, owner])
    async def remove(project_id: int) -> int:
        calls.append("delete")
        return project_id

    parent.include_router(child)
    app = Composition(features=[Feature(name="projects", routers=[parent])]).build(
        FastAPI()
    )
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


def test_nested_gate_errors_are_shared_by_http_and_sse() -> None:
    class Missing(Exception):
        pass

    missing = Error(error=Missing, status=404, code="project_missing")
    conflict = Error(error=ReadOnly, status=409, code="read_only")

    @gate(requires=signed_in, raises=[missing])
    async def visible(project_id: int) -> bool:
        if project_id == 0:
            raise Missing
        return True

    @gate(requires=visible)
    def editor(user: CurrentUser) -> bool:
        return user.name == "alice"

    router = Router()

    @router.get("/{project_id}/settings", requires=editor, raises=[conflict])
    async def settings() -> str:
        raise ReadOnly

    @router.get(
        "/{project_id}/events", requires=editor, response_class=EventSourceResponse
    )
    async def events() -> AsyncIterator[int]:
        yield 1

    app = Composition(features=[Feature(name="projects", routers=[router])]).build(
        FastAPI()
    )
    paths = app.openapi()["paths"]
    with TestClient(app) as client:
        for resource in ("settings", "events"):
            operation = paths[f"/{{project_id}}/{resource}"]["get"]
            assert {"401", "403", "404"} <= operation["responses"].keys()
            result = client.get(f"/0/{resource}", headers={"cookie": "access=alice"})
            assert result.status_code == 404
            assert result.json()["code"] == "project_missing"
        assert "409" in paths["/{project_id}/settings"]["get"]["responses"]
        assert "409" not in paths["/{project_id}/events"]["get"]["responses"]
        assert (
            client.get("/7/settings", headers={"cookie": "access=alice"}).status_code
            == 409
        )


def test_stream_admission_rejects_before_the_generator_runs() -> None:
    opened: list[bool] = []

    @gate(
        requires=signed_in,
        denied=Error(error=ReadOnly, status=403, code="read_only"),
    )
    def editor(user: CurrentUser) -> bool:
        return user.name == "editor"

    router = Router()

    @router.get("/events", requires=editor, response_class=EventSourceResponse)
    async def events() -> AsyncIterator[int]:
        opened.append(True)
        yield 1

    app = Composition(features=[Feature(name="events", routers=[router])]).build(
        FastAPI()
    )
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
def test_only_literal_true_grants_access(decision: Any) -> None:
    @gate()
    def allowed() -> bool:
        return decision

    router = Router(requires=allowed)

    @router.get("/restricted")
    async def restricted() -> str:
        return "secret"

    app = Composition(features=[Feature(name="test", routers=[router])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        assert client.get("/restricted").status_code == 403


def test_missing_authentication_service_fails_preflight() -> None:
    @authenticated(denied=login_required)
    async def needs_service(service: Inject[Renewal]) -> Account:
        return Account(service.name)

    router = Router()

    @router.get("/protected")
    async def protected() -> str:
        return "secret"

    composition = Composition(
        features=[Feature(name="users", routers=[router])],
        router_factory=lambda: Router(prefix="/api", requires=needs_service),
    )
    report = composition.check(FastAPI())
    assert any(
        issue.code == "canon.providers.E003" and "Renewal" in issue.message
        for issue in report.issues
    )


def test_authentication_shares_one_lookup_with_gates_handler_and_service() -> None:
    looked_up: list[Account] = []

    class Accounts:
        async def authenticate(self, name: str) -> Account:
            account = Account(name)
            looked_up.append(account)
            return account

    @dataclass(frozen=True, slots=True)
    class Invitations:
        actor: Account

    services = Provider(scope=Scope.REQUEST)
    services.provide(Accounts)
    services.provide(Invitations)

    @authenticated(denied=login_required)
    async def login(connection: HTTPConnection, accounts: Inject[Accounts]) -> Account:
        return await accounts.authenticate(connection.cookies["access"])

    @gate(requires=login)
    def member(user: CurrentUser) -> bool:
        return user is looked_up[-1]

    @gate(requires=member)
    def can_manage(project_id: int, user: CurrentUser) -> bool:
        return project_id == 7 and user is looked_up[-1]

    router = Router(requires=login)

    @router.post("/projects/{project_id}/invitations", requires=can_manage)
    async def invite(
        project_id: int, user: CurrentUser, service: Inject[Invitations]
    ) -> str:
        assert service.actor is user is looked_up[-1]
        return user.name

    app = Composition(
        features=[Feature(name="projects", routers=[router], providers=[services])]
    ).build(FastAPI())
    with TestClient(app) as client:
        for name in ("alice", "bob"):
            client.cookies.set("access", name)
            assert client.post("/projects/7/invitations").json() == name
    assert [user.name for user in looked_up] == ["alice", "bob"]


def test_sse_receives_the_verified_value_after_authentication_scope_closes() -> None:
    lifecycle: list[str] = []

    class Accounts(Provider):
        @provide(scope=Scope.REQUEST)
        async def name(self) -> AsyncIterator[str]:
            try:
                yield "alice"
            finally:
                lifecycle.append("closed")

    @authenticated(denied=login_required)
    async def login(name: Inject[str]) -> Account:
        lifecycle.append("login")
        return Account(name)

    router = Router(requires=login)

    @router.get("/events", response_class=EventSourceResponse)
    async def events(user: CurrentUser) -> AsyncIterator[str]:
        lifecycle.append("stream")
        yield user.name

    app = Composition(
        features=[Feature(name="events", routers=[router], providers=[Accounts])]
    ).build(FastAPI())
    with TestClient(app) as client:
        assert "alice" in client.get("/events").text
    assert lifecycle == ["login", "closed", "stream"]


async def test_download_binds_the_actor_without_changing_the_app_factory() -> None:
    @dataclass(frozen=True, slots=True)
    class Export:
        actor: Account

        async def __call__(self) -> bytes:
            return self.actor.name.encode()

    class Exports(Provider):
        export = provide(Export, scope=Scope.REQUEST)

        @provide(scope=Scope.APP)
        def scoped(self, container: AsyncContainer) -> Scoped[Export]:
            return Scoped(container, Export)

    router = Router(requires=signed_in)

    @router.get("/download")
    async def download(export: Inject[Scoped[Export]]) -> StreamingResponse:
        async def chunks() -> AsyncIterator[bytes]:
            async with export.open() as generate:
                content = await generate()
            yield content

        return StreamingResponse(chunks())

    app = Composition(
        features=[Feature(name="downloads", routers=[router], providers=[Exports])]
    ).build(FastAPI())
    async with (
        asyncio.timeout(5),
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        response = await client.get("/download", headers={"cookie": "access=alice"})
        assert response.content == b"alice"
        worker = await app.state.dishka_container.get(Scoped[Export])
        with pytest.raises(NoContextValueError):
            async with worker.open():
                pytest.fail("A worker must not inherit the request identity")


def test_identity_cannot_also_have_a_provider() -> None:
    router = Router(requires=signed_in)
    router.get("/me")(lambda: True)
    duplicate = Provider(scope=Scope.REQUEST)
    duplicate.provide(Account)
    composition = Composition(
        features=[Feature(name="users", routers=[router], providers=[duplicate])]
    )
    report = composition.check(FastAPI())
    assert any(
        "Account, which a gate supplies" in issue.message for issue in report.issues
    )


def test_other_routes_cannot_inject_an_identity_without_authentication() -> None:
    router = Router(requires=public_access)
    router.get("/me", requires=signed_in)(lambda: True)

    @router.get("/public")
    async def public(user: CurrentUser) -> str:
        return user.name

    report = Composition(features=[Feature(name="users", routers=[router])]).check(
        FastAPI()
    )
    assert any(
        issue.code == "canon.providers.E003" and "/public" in issue.message
        for issue in report.issues
    )


def test_invalid_authentication_result_never_reaches_a_handler() -> None:
    invalid: Any = None

    @authenticated(denied=login_required)
    async def broken() -> Account:
        return invalid

    router = Router(requires=broken)

    @router.get("/me")
    async def me() -> str:
        pytest.fail("The invalid identity was accepted")

    app = Composition(features=[Feature(name="users", routers=[router])]).build(
        FastAPI()
    )
    with TestClient(app) as client, pytest.raises(ConfigurationError, match="Account"):
        client.get("/me")
