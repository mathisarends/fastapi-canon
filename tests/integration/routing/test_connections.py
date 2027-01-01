from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection
from starlette.testclient import WebSocketTestSession

from fastapi_canon import (
    Application,
    Error,
    Feature,
    Router,
    WebSocket,
    authenticated,
    export_contracts,
    inspect_app,
)
from fastapi_canon.contracts import ContractSelection
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError


class LoginRequired(Exception):
    pass


class Locked(Exception):
    pass


LOGIN = Error(error=LoginRequired, status=401, code="login_required")
LOCKED = Error(error=Locked, status=423, code="locked")


@dataclass(frozen=True)
class Account:
    name: str


@authenticated(denied=LOGIN)
async def signed_in(connection: HTTPConnection) -> Account:
    name = connection.headers.get("X-User")
    if not name:
        raise LoginRequired
    return Account(name)


def _call(
    socket: WebSocketTestSession, method: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    request: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        request["params"] = params
    socket.send_json(request)
    response: dict[str, Any] = socket.receive_json()
    return response


def _routers() -> tuple[Router, Router]:
    tasks = Router(namespace="tasks")
    projects = Router(namespace="projects")

    @tasks.ws.method()
    async def complete(task_id: int) -> int:
        return task_id

    @tasks.ws.stream()
    async def history() -> AsyncIterator[int]:
        yield 1

    @projects.ws.method()
    async def rename(title: str) -> str:
        return title

    return tasks, projects


def _operations(document: dict[str, Any]) -> list[str]:
    methods = [method["name"] for method in document["methods"]]
    streams = [stream["name"] for stream in document["x-canon-streams"]]
    return sorted([*methods, *streams])


def test_features_share_one_connection() -> None:
    tasks, projects = _routers()
    composition = Application(
        prefix="/api",
        features=[
            Feature(name="tasks", routers=[tasks]),
            Feature(name="projects", routers=[projects]),
        ],
    )
    app = composition.build(FastAPI())

    with TestClient(app).websocket_connect("/api/ws") as socket:
        assert _call(socket, "tasks.complete", {"task_id": 3})["result"] == 3
        assert _call(socket, "projects.rename", {"title": "x"})["result"] == "x"

    owners = {
        operation.operation_id: feature.name
        for feature in inspect_app(app).features
        for operation in feature.websocket_operations
    }
    assert owners == {
        "tasks.complete": "tasks",
        "tasks.history": "tasks",
        "projects.rename": "projects",
    }


def test_application_websocket_configures_the_shared_connection() -> None:
    tasks, _ = _routers()
    composition = Application(
        features=[Feature(name="tasks", routers=[tasks])],
        websocket=WebSocket("/realtime", requires=signed_in, raises=[LOCKED]),
    )
    app = composition.build(FastAPI())
    client = TestClient(app)

    with client.websocket_connect("/realtime", headers={"X-User": "ada"}) as socket:
        assert _call(socket, "tasks.complete", {"task_id": 3})["result"] == 3
    schemas = export_contracts(app).openapi["components"]["schemas"]
    assert {"LoginRequiredProblem", "LockedProblem"} <= set(schemas)


def test_application_websocket_cannot_be_a_session_connection() -> None:
    tasks, _ = _routers()
    feature = Feature(name="tasks", routers=[tasks])

    with pytest.raises(FeatureConfigurationError, match="give one router its own"):
        Application(features=[feature], websocket=WebSocket(session=True))


def test_router_gates_run_for_each_call_on_the_shared_connection() -> None:
    tasks = Router(namespace="tasks", requires=signed_in)
    projects = Router(namespace="projects")

    @tasks.ws.method()
    async def complete(task_id: int) -> int:
        return task_id

    @projects.ws.method()
    async def rename() -> int:
        return 2

    feature = Feature(name="workspace", routers=[tasks, projects])
    app = Application(features=[feature]).build(FastAPI())

    with TestClient(app).websocket_connect("/ws") as socket:
        assert _call(socket, "projects.rename")["result"] == 2
        denied = _call(socket, "tasks.complete", {"task_id": 3})
        assert denied["error"]["data"]["problem"]["code"] == "login_required"
    with TestClient(app).websocket_connect("/ws", headers={"X-User": "ada"}) as socket:
        assert _call(socket, "tasks.complete", {"task_id": 3})["result"] == 3


def test_router_errors_reach_operations_below_a_router_connection() -> None:
    members = Router(namespace="members")
    session = Router(prefix="/session", websocket=WebSocket("/socket"))
    session.include_router(members)
    api = Router(raises=[LOCKED], include=[session])

    @members.ws.method()
    async def invite() -> None:
        raise Locked("Locked")

    app = Application(features=[Feature(name="team", routers=[api])]).build(FastAPI())

    with TestClient(app).websocket_connect("/session/socket") as socket:
        problem = _call(socket, "members.invite")["error"]["data"]["problem"]
    assert problem["code"] == "locked"


def test_a_router_without_a_namespace_joins_the_session_of_its_parent() -> None:
    shortcuts = Router()
    terminal = Router(
        namespace="terminal",
        websocket=WebSocket("/terminal", session=True),
        include=[shortcuts],
    )

    @shortcuts.ws.method()
    async def clear() -> str:
        return "cleared"

    app = Application(features=[Feature(name="terminal", routers=[terminal])]).build(
        FastAPI()
    )

    openrpc = export_contracts(app).openrpc
    assert openrpc is not None
    assert [
        (method["name"], method["x-canon-session"]) for method in openrpc["methods"]
    ] == [("terminal.clear", "terminal")]
    with TestClient(app).websocket_connect("/terminal") as socket:
        assert _call(socket, "terminal.clear")["result"] == "cleared"


def test_operations_below_a_plain_router_are_served() -> None:
    tasks, _ = _routers()
    parent = APIRouter(prefix="/nested")
    parent.include_router(tasks)
    feature = Feature(name="tasks", routers=[parent])
    app = Application(features=[feature]).build(FastAPI())

    with TestClient(app).websocket_connect("/ws") as socket:
        assert _call(socket, "tasks.complete", {"task_id": 3})["result"] == 3


def _verified() -> None:
    return None


@pytest.mark.parametrize(
    "parent",
    [
        pytest.param(
            lambda: Router(dependencies=[Depends(_verified)]), id="canon-router"
        ),
        pytest.param(
            lambda: APIRouter(dependencies=[Depends(_verified)]), id="plain-router"
        ),
    ],
)
def test_router_dependencies_cannot_guard_shared_operations(parent: Any) -> None:
    tasks, _ = _routers()
    guarded = parent()
    guarded.include_router(tasks)
    feature = Feature(name="tasks", routers=[guarded])

    with pytest.raises(ConfigurationError, match="dependencies do not run"):
        Application(features=[feature])


def test_router_dependencies_run_for_its_own_connection() -> None:
    calls: list[str] = []

    def verified() -> None:
        calls.append("verified")

    tasks = Router(
        namespace="tasks",
        websocket=WebSocket("/tasks"),
        dependencies=[Depends(verified)],
    )

    @tasks.ws.method()
    async def complete() -> int:
        return 1

    app = Application(features=[Feature(name="tasks", routers=[tasks])]).build(
        FastAPI()
    )

    with TestClient(app).websocket_connect("/tasks") as socket:
        assert _call(socket, "tasks.complete")["result"] == 1
    assert calls == ["verified"]


def test_contract_selection_exports_the_operations_of_its_features() -> None:
    tasks, projects = _routers()
    task_feature = Feature(name="tasks", routers=[tasks])
    project_feature = Feature(name="projects", routers=[projects])
    app = Application(features=[project_feature, task_feature]).build(FastAPI())

    def exported(selection: ContractSelection | None) -> list[str]:
        document = export_contracts(app, selection=selection).openrpc
        assert document is not None
        return _operations(document)

    everything = ["projects.rename", "tasks.complete", "tasks.history"]
    assert exported(None) == everything
    assert exported(ContractSelection(features=(project_feature,))) == [
        "projects.rename"
    ]
    assert exported(ContractSelection(features=("tasks",))) == [
        "tasks.complete",
        "tasks.history",
    ]
    assert exported(ContractSelection(paths=("/ws",))) == everything
