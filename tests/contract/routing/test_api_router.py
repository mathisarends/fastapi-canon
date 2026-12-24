from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.sse import EventSourceResponse

from fastapi_canon import Composition, Feature, Router, WebSocket, export_contracts


def test_one_router_exports_http_sse_and_websocket_with_effective_paths() -> None:
    called: list[str] = []
    router = Router(prefix="/projects", websocket=WebSocket("/{project_id}/session"))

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

    projects = Router(namespace="projects")
    tasks = Router(namespace="tasks")

    @projects.ws.method("rename")
    async def rename() -> None:
        called.append("websocket")

    @tasks.ws.method("create")
    async def create() -> None:
        called.append("websocket")

    router.include_routers(projects, tasks)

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
    projects = Router(
        prefix="/projects",
        namespace="projects",
        websocket=WebSocket("/{project_id}/session"),
    )
    tasks = Router(
        prefix="/projects",
        namespace="tasks",
        websocket=WebSocket("/{project_id}/tasks/session"),
    )

    @projects.ws.method("rename")
    async def rename() -> None:
        return None

    @tasks.ws.method("create")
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
