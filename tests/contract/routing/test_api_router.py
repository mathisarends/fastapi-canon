from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.sse import EventSourceResponse

from fastapi_canon import (
    Composition,
    Feature,
    Router,
    WebSocket,
    WebSocketNamespace,
    export_contracts,
)


def test_one_router_exports_http_sse_and_websocket_with_effective_paths() -> None:
    called: list[str] = []
    router = Router(prefix="/projects")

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

    projects = WebSocketNamespace("projects")
    tasks = WebSocketNamespace("tasks")

    @projects.method("rename")
    async def rename() -> None:
        called.append("websocket")

    @tasks.method("create")
    async def create() -> None:
        called.append("websocket")

    session = WebSocket("/{project_id}/session", namespaces=[projects, tasks])
    router.include_websocket(session)

    parent = Router(prefix="/v1")
    parent.include_router(router)
    app = Composition(features=[Feature(name="projects", routers=[parent])]).build(
        FastAPI()
    )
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
    projects = WebSocketNamespace("projects")
    tasks = WebSocketNamespace("tasks")

    @projects.method("rename")
    async def rename() -> None:
        return None

    @tasks.method("create")
    async def create() -> None:
        return None

    router = Router(prefix="/projects")
    socket = WebSocket("/{project_id}/session", namespaces=[projects])
    router.include_websocket(socket)
    endpoint = WebSocket("/{project_id}/tasks/session", namespaces=[tasks])
    router.include_websocket(endpoint)
    app = FastAPI()
    app.include_router(router)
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
