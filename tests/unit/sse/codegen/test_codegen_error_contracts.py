import json
from collections.abc import AsyncIterator
from typing import Literal

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from fastapi_canon.codegen.openapi import ContractError, export_schema
from fastapi_canon.sse.codegen import build_ir, generate_python, generate_typescript
from tests.fixtures.sse.agent_runs.errors import consume_with_errors
from tests.fixtures.sse.agent_runs.generated_python import (
    Client,
    HttpError,
    ProblemError,
    ProtocolError,
)
from tests.unit.sse.codegen.helpers import event_document, load_package


class MissingResource(Exception):
    pass


class MissingProblem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Literal["missing"]
    status: Literal[404]
    title: Literal["Not found"]
    type: Literal["urn:example:missing"]


VALIDATION = {
    "type": "urn:fastapi-canon:problem/validation_error",
    "title": "Request validation failed",
    "code": "validation_error",
    "status": 422,
    "issues": [{"code": "too_short", "message": "Invalid", "path": ["path"]}],
}


def validation_response(body, media_type):
    content = body.encode() if isinstance(body, str) else json.dumps(body).encode()

    def respond(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422, content=content, headers={"Content-Type": media_type}
        )

    return httpx.MockTransport(respond)


async def test_python_consumer_example_handles_validation_problems(capsys):
    async with (
        httpx.AsyncClient(
            transport=validation_response(VALIDATION, "application/problem+json")
        ) as http,
        Client("http://example.test", http_client=http) as client,
    ):
        await consume_with_errors(client, "demo")
    assert capsys.readouterr().out == "Invalid stream parameters ['Invalid']\n"


@pytest.mark.parametrize(
    ("body", "media_type", "expected"),
    [
        ({**VALIDATION, "issues": [{}]}, "application/problem+json", ProtocolError),
        ({**VALIDATION, "code": "other"}, "application/problem+json", ProtocolError),
        (
            {**VALIDATION, "type": "urn:unknown"},
            "application/problem+json",
            ProblemError,
        ),
        (VALIDATION, "application/json", HttpError),
        ("<html>Bad gateway</html>", "text/html", HttpError),
        ([], "application/json", HttpError),
    ],
)
async def test_python_consumer_example_reraises_other_failures(
    body, media_type, expected
):
    async with (
        httpx.AsyncClient(transport=validation_response(body, media_type)) as http,
        Client("http://example.test", http_client=http) as client,
    ):
        with pytest.raises(expected):
            await consume_with_errors(client, "demo")


async def test_standalone_http_problem_preserves_details_and_supports_body_aliases(
    tmp_path,
):
    app = _problem_app()
    contract = build_ir(export_schema(app))
    with load_package(tmp_path, generate_python(contract)) as sdk:
        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as http,
            sdk.Client("http://example.test", http_client=http) as client,
        ):
            with pytest.raises(sdk.ProblemError) as caught:
                _ = [item async for item in client.events()]
        error = caught.value
        assert error.problem.status == 404
        details = error.problem.model_dump(exclude_unset=True)
        body = TypeAdapter(sdk.models.EventsErrorBody).validate_python(details)
        assert isinstance(body, sdk.models.EventsError0)
        legacy = TypeAdapter(sdk.models.EventsError).validate_python(details)
        assert body.model_dump() == legacy.model_dump() == details
        assert body.code == "missing"
        for invalid in ("<html>Bad gateway</html>", None, {}, {"code": "missing"}):
            with pytest.raises(ValidationError):
                TypeAdapter(sdk.models.EventsErrorBody).validate_python(invalid)
    typescript = generate_typescript(contract)
    api = typescript["_root/api.ts"]
    assert "export type EventsErrorBody" in api
    assert "export type EventsError = EventsErrorBody;" in api
    assert "404 application/problem+json" in api
    assert "isHttpError" in typescript["index.ts"]


@pytest.mark.parametrize("language", ["typescript", "python"])
@pytest.mark.parametrize("suffix", ["Error", "ErrorBody"])
def test_public_error_alias_collisions_are_diagnosed(language, suffix):
    document = event_document(str)
    name = "Events" + suffix
    document["components"] = {"schemas": {name: {"type": "string"}}}
    operation = document["paths"]["/events"]["get"]
    data = operation["responses"]["200"]["content"]["text/event-stream"]["itemSchema"][
        "properties"
    ]["data"]
    data["contentSchema"] = {"$ref": f"#/components/schemas/{name}"}
    operation["responses"]["404"] = {
        "description": "Missing",
        "content": {"application/problem+json": {"schema": {"type": "string"}}},
    }
    render = generate_python if language == "python" else generate_typescript
    with pytest.raises(ContractError, match="collision"):
        render(build_ir(document))


def _problem_app():
    router = APIRouter()

    def require_resource() -> None:
        raise MissingResource

    @router.get(
        "/events",
        response_class=EventSourceResponse,
        operation_id="events",
        dependencies=[Depends(require_resource)],
        responses={
            404: {
                "description": "Not found",
                "content": {
                    "application/problem+json": {
                        "schema": MissingProblem.model_json_schema()
                    }
                },
            }
        },
    )
    async def events() -> AsyncIterator[str]:
        yield "unreachable"

    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(MissingResource)
    async def missing_response(
        _request: Request, _error: MissingResource
    ) -> JSONResponse:
        problem = MissingProblem(
            code="missing", status=404, title="Not found", type="urn:example:missing"
        )
        return JSONResponse(
            problem.model_dump(), status_code=404, media_type="application/problem+json"
        )

    return app
