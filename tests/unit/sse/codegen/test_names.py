import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from fastapi_canon import Composition, Feature, Router
from fastapi_canon.codegen.openapi import ContractError, export_schema
from fastapi_canon.sse.codegen import build_ir, generate_python, generate_typescript
from pydantic import BaseModel
from tests.unit.sse.codegen.helpers import (
    compile_typescript,
    load_package,
)


class Event(BaseModel):
    source: str


def _app() -> FastAPI:
    projects = Router(namespace="projects")
    members = Router(namespace="projects.members")
    agent = Router(tags=["agent"])

    @projects.get(
        "/projects/{project_id}/events",
        response_class=EventSourceResponse,
        tags=["projects"],
    )
    async def events(project_id: int) -> AsyncIterator[Event]:
        yield Event(source=f"projects.events:{project_id}")

    @members.get(
        "/projects/{project_id}/members/updates", response_class=EventSourceResponse
    )
    async def updates(project_id: int) -> AsyncIterator[Event]:
        yield Event(source=f"projects.members.updates:{project_id}")

    @agent.get("/agent/follow", response_class=EventSourceResponse)
    async def follow() -> AsyncIterator[Event]:
        yield Event(source="agent.follow")

    feature = Feature(name="streams", routers=(projects, members, agent))
    return Composition(features=(feature,)).build(FastAPI())


async def test_python_client_uses_only_operation_namespaces(tmp_path):
    app = _app()
    files = generate_python(build_ir(export_schema(app)))
    with load_package(tmp_path, files) as sdk:
        async with (
            asyncio.timeout(15),
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as http,
            sdk.Client("http://test", http_client=http) as client,
        ):
            received = [
                event.source
                for stream in (
                    client.projects.events(project_id=1),
                    client.projects.members.updates(project_id=2),
                    client.follow(),
                )
                async for event in stream
            ]
    assert received == [
        "projects.events:1",
        "projects.members.updates:2",
        "agent.follow",
    ]


def test_typescript_client_uses_only_operation_namespaces(tmp_path):
    document = export_schema(_app())
    document["paths"]["/extra"] = {
        "get": {
            **document["paths"]["/agent/follow"]["get"],
            "operationId": "default.delete",
        }
    }
    files = generate_typescript(build_ir(document))
    result = compile_typescript(
        tmp_path,
        files,
        'import { createClient } from "./index.js";\n'
        'const client = createClient({ baseUrl: "http://test" });\n'
        "export const streams = [\n"
        "  client.projects.events({ projectId: 1 }),\n"
        "  client.projects.members.updates({ projectId: 2 }),\n"
        "  client.follow(),\n"
        "  client.default.delete(),\n"
        "];\n"
        "// @ts-expect-error: the namespace already identifies the resource\n"
        "client.projects.projectsEvents({ projectId: 1 });\n",
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("operation_ids", "message"),
    [
        (("projects.members", "projects.members.updates"), "share a name"),
        (("projects.foo", "projects.bar", "projects"), "share a name"),
    ],
)
def test_client_paths_reject_ambiguous_generated_names(operation_ids, message):
    document = export_schema(_app())
    operations = [
        path["get"]
        for path in document["paths"].values()
        if "text/event-stream" in path["get"]["responses"]["200"]["content"]
    ]
    for operation, operation_id in zip(operations, operation_ids, strict=False):
        operation["operationId"] = operation_id
    with pytest.raises(ContractError, match=message):
        build_ir(document)
