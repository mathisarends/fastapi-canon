from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from fastapi_canon import Error
from fastapi_canon.error.registry import ErrorRegistry


class Missing(Exception):
    pass


def registry(*errors: Error[Any]) -> ErrorRegistry:
    return ErrorRegistry(
        errors=list(errors),
        type_base="https://example.test/problems",
    )


def test_framework_generated_404_and_405_are_problem_details() -> None:
    app = FastAPI()

    @app.get("/existing")
    async def existing() -> None:
        return None

    registry().install(app)
    with TestClient(app) as client:
        not_found = client.get("/missing")
        method_not_allowed = client.post("/existing")

    assert not_found.status_code == 404
    assert not_found.headers["content-type"] == "application/problem+json"
    assert not_found.json() == {
        "type": "about:blank",
        "title": "Not Found",
        "status": 404,
        "code": "http_404",
        "detail": "Not Found",
    }
    assert method_not_allowed.status_code == 405
    assert method_not_allowed.json()["code"] == "http_405"
    assert method_not_allowed.headers["allow"] in {"GET", "GET, HEAD"}


def test_not_modified_exception_keeps_an_empty_body_and_headers() -> None:
    app = FastAPI()

    @app.get("/cache")
    async def cached() -> None:
        raise HTTPException(status_code=304, headers={"ETag": '"v1"'})

    registry().install(app)
    with TestClient(app) as client:
        response = client.get("/cache", headers={"If-None-Match": '"v1"'})

    assert response.status_code == 304
    assert response.content == b""
    assert response.headers["etag"] == '"v1"'
    assert "content-type" not in response.headers


def test_declared_error_does_not_change_custom_success_response_class() -> None:
    missing = Error(
        error=Missing,
        status=404,
        code="resource_missing",
        title="Resource missing",
    )
    errors = registry(missing)
    router = APIRouter()

    @router.get(
        "/text", responses=errors.responses(missing), response_class=PlainTextResponse
    )
    async def text() -> str:
        return "ready"

    app = FastAPI()
    app.include_router(router)
    errors.install(app)
    with TestClient(app) as client:
        response = client.get("/text")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == "ready"


def test_debug_mode_keeps_starlette_debug_response_precedence() -> None:
    app = FastAPI(debug=True)

    @app.get("/failure")
    async def failure() -> None:
        raise RuntimeError("debug marker")

    registry().install(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/failure", headers={"accept": "text/html"})

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("text/html")
    assert "debug marker" in response.text
