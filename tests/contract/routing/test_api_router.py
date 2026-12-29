from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.sse import EventSourceResponse

from fastapi_canon import (
    Composition,
    Feature,
    Router,
    WebSocket,
    export_contracts,
    inspect_app,
    public,
)


def test_http_idempotence_is_declared_per_operation() -> None:
    tasks = Router(requires=public, prefix="/tasks")
    extra = {"x-audit": "tasks"}

    @tasks.put("/{task_id}", idempotent=True, openapi_extra=extra)
    async def rename(task_id: int) -> int:
        return task_id

    @tasks.post("/", openapi_extra=extra)
    async def create() -> int:
        return 1

    parent = Router(prefix="/api", include=[tasks])
    app = Composition(features=[Feature(name="tasks", routers=[parent])]).build(
        FastAPI()
    )
    document = export_contracts(app).openapi
    assert document is not None
    rename_op = document["paths"]["/api/tasks/{task_id}"]["put"]
    assert rename_op["x-canon-idempotent"] is True
    assert rename_op["x-audit"] == "tasks"
    assert "x-canon-idempotent" not in document["paths"]["/api/tasks/"]["post"]
    assert extra == {"x-audit": "tasks"}


def test_one_router_exports_http_sse_and_websocket_with_effective_paths() -> None:
    called: list[str] = []
    projects = Router(requires=public, namespace="projects")
    tasks = Router(requires=public, namespace="tasks")

    @projects.ws.method(name="rename")
    async def rename() -> None:
        called.append("websocket")

    @tasks.ws.method(name="create")
    async def create() -> None:
        called.append("websocket")

    router = Router(
        requires=public,
        prefix="/projects",
        include=[projects, tasks],
        websocket=WebSocket("/{project_id}/session"),
    )

    @router.get("/{project_id}", operation_id="get_project")
    async def project(project_id: str) -> str:
        called.append("http")
        return project_id

    @router.get(
        "/{project_id}/events",
        response_class=EventSourceResponse,
        operation_id="project_events",
    )
    async def events(project_id: str) -> AsyncIterator[str]:
        called.append("sse")
        yield project_id

    parent = Router(prefix="/v1", include=[router])
    app = Composition(
        websocket=WebSocket(requires=public),
        features=[Feature(name="projects", routers=[parent])],
    ).build(FastAPI())
    contracts = export_contracts(app)
    assert called == []
    assert contracts.openapi is not None
    assert set(contracts.openapi["paths"]) == {
        "/v1/projects/{project_id}",
        "/v1/projects/{project_id}/events",
    }
    stream = contracts.openapi["paths"]["/v1/projects/{project_id}/events"]["get"]
    assert stream["x-canon-stream"]["completeEvent"] == "canon.complete"
    assert contracts.openrpc is not None
    assert {method["name"] for method in contracts.openrpc["methods"]} == {
        "projects.rename",
        "tasks.create",
    }
    assert contracts.openrpc["servers"][0]["url"] == (
        "{baseUrl}/v1/projects/{project_id}/session"
    )


def test_multiple_channel_endpoints_with_the_same_suffix_export_separately() -> None:
    projects = Router(
        prefix="/projects",
        namespace="projects",
        websocket=WebSocket("/{project_id}/session", requires=public),
    )
    tasks = Router(
        prefix="/projects",
        namespace="tasks",
        websocket=WebSocket("/{project_id}/tasks/session", requires=public),
    )

    @projects.ws.method(requires=public, name="rename")
    async def rename() -> None:
        return None

    @tasks.ws.method(requires=public, name="create")
    async def create() -> None:
        return None

    app = Composition(
        features=[Feature(name="projects", routers=[projects, tasks])]
    ).build(FastAPI())
    contract = export_contracts(app, kinds=["openrpc"]).openrpc
    assert contract is not None
    assert {server["url"] for server in contract["servers"]} == {
        "{baseUrl}/projects/{project_id}/session",
        "{baseUrl}/projects/{project_id}/tasks/session",
    }
    assert {server["name"] for server in contract["servers"]} == {
        "websocket_projects_project_id_session",
        "websocket_projects_project_id_tasks_session",
    }
    assert {method["name"] for method in contract["methods"]} == {
        "projects.rename",
        "tasks.create",
    }


def test_operation_overrides_are_relative_to_the_websocket_namespace() -> None:
    router = Router(requires=public, namespace="media")

    @router.socket("/chat", name="talk")
    async def echo(message: str) -> str:
        return message

    @router.stream("/frames", name="screen")
    async def video() -> AsyncIterator[bytes]:
        yield b"frame"

    app = Composition(features=[Feature(name="other", routers=[router])]).build(
        FastAPI()
    )
    document = export_contracts(app).openrpc
    assert document is not None
    (socket,) = document["x-canon-sockets"]
    (binary,) = document["x-canon-binary-streams"]
    assert (socket["name"], socket["url"]) == ("media.talk", "{baseUrl}/chat")
    assert (binary["name"], binary["url"]) == ("media.screen", "{baseUrl}/frames")
    operations = inspect_app(app).features[0].websocket_operations
    assert {operation.operation_id for operation in operations} == {
        "media.talk",
        "media.screen",
    }
