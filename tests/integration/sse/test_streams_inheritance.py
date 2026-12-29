import json
from collections.abc import AsyncIterator, Iterator

import pytest
from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from examples.canonical_errors.app import ProjectMissing, project_missing
from fastapi_canon import (
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Router,
    inspect_app,
    public as public_access,
)
from tests.fixtures.feature_errors import create_app, missing, router


def test_feature_errors_cover_dependencies_before_http_and_stream_responses() -> None:
    app = create_app()
    paths = app.openapi()["paths"]
    with TestClient(app) as client:
        for path in ("/jobs", "/events"):
            response = client.get(path)
            assert response.status_code == 404
            assert response.json()["code"] == "missing"
            assert "404" in paths[path]["get"]["responses"]
    assert paths["/events"]["get"]["x-canon-stream"]["problems"] == []
    for operation in inspect_app(app).operations:
        (error,) = operation.errors
        assert (error.code, error.origin) == ("missing", "feature")
    other = Composition(features=[Feature(name="other", routers=[router])]).build(
        FastAPI()
    )
    assert "404" not in other.openapi()["paths"]["/jobs"]["get"]["responses"]


def test_feature_responses_stay_local_under_a_shared_prefix() -> None:
    public = Router(requires=public_access)

    @public.get("/info")
    async def info() -> str:
        return "public"

    app = Composition(
        prefix="/api",
        features=[
            Feature(name="jobs", routers=[router], raises=[missing]),
            Feature(name="public", routers=[public]),
        ],
    ).build(FastAPI())
    paths = app.openapi()["paths"]
    assert "404" in paths["/api/jobs"]["get"]["responses"]
    assert "404" not in paths["/api/info"]["get"]["responses"]


@pytest.mark.parametrize("inheritance", ["router", "composition"])
@pytest.mark.parametrize("synchronous", [False, True])
def test_inherited_stream_errors_match_terminal_contract(
    inheritance: str, synchronous: bool
) -> None:
    local_error = Error(error=ValueError, status=400, code="invalid", title="Invalid")
    child = Router(requires=public_access, prefix="/projects")

    async def asynchronous_events() -> AsyncIterator[int]:
        yield 1
        raise ProjectMissing("private failure")

    def synchronous_events() -> Iterator[int]:
        yield 1
        raise ProjectMissing("private failure")

    child.get(
        "/events",
        response_class=EventSourceResponse,
        raises=[local_error],
        operation_id="projects.events",
    )(synchronous_events if synchronous else asynchronous_events)
    parent = Router(raises=[project_missing] if inheritance == "router" else ())
    parent.include_router(child, prefix="/nested")
    app = Composition(
        features=[Feature(name="projects", routers=[parent])],
        errors=ErrorOptions(type_base="urn:inherited:problem"),
        router_factory=(
            (lambda: Router(prefix="/api", raises=[project_missing]))
            if inheritance == "composition"
            else (lambda: Router(prefix="/api"))
        ),
    ).build(FastAPI())

    with TestClient(app) as client:
        response = client.get("/api/nested/projects/events")
    frame = response.text.split("event: canon.problem\n", 1)[1]
    problem = json.loads(frame.split("data: ", 1)[1])
    assert response.status_code == 200
    assert problem["code"] == "project_missing"
    assert problem["type"] == "urn:inherited:problem/project_missing"
    assert "status" not in problem
    assert "private failure" not in response.text
    assert "canon.complete" not in response.text
    document = app.openapi()
    operation = document["paths"]["/api/nested/projects/events"]["get"]
    assert "404" in operation["responses"]
    assert operation["x-canon-stream"]["problems"] == [
        {"$ref": "#/components/schemas/InvalidProblemEmbedded"},
        {"$ref": "#/components/schemas/ProjectMissingProblemEmbedded"},
    ]
    schema = {
        "anyOf": operation["x-canon-stream"]["problems"],
        "components": document["components"],
    }
    Draft202012Validator(schema).validate(problem)


def test_inherited_stream_errors_stay_local_to_each_inclusion() -> None:
    child = Router(requires=public_access)

    @child.get("/events", response_class=EventSourceResponse)
    async def events() -> AsyncIterator[int]:
        yield 1
        raise ProjectMissing("private failure")

    protected = Router(raises=[project_missing])
    protected.include_router(child)
    first = Composition(features=[Feature(name="projects", routers=[protected])]).build(
        FastAPI()
    )
    second = Composition(
        features=[Feature(name="projects", routers=[child], raises=[project_missing])]
    ).build(FastAPI())

    with TestClient(first) as client:
        inherited = client.get("/events")
    with TestClient(second) as client:
        undeclared = client.get("/events")
    assert '"code": "project_missing"' in inherited.text
    assert '"code": "internal_error"' in undeclared.text
    assert (
        second.openapi()["paths"]["/events"]["get"]["x-canon-stream"]["problems"] == []
    )
