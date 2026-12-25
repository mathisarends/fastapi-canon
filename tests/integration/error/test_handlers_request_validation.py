from typing import Annotated, Any

import pytest
from fastapi import Cookie, FastAPI, Header, Path, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel

from fastapi_canon.error.registry import ErrorRegistry


class Body(BaseModel):
    count: int


def make_app() -> FastAPI:
    app = FastAPI()

    @app.post("/body")
    async def body(payload: Body) -> None:
        del payload

    @app.get("/path/{item_id}")
    async def path(item_id: Annotated[int, Path()]) -> None:
        del item_id

    @app.get("/query")
    async def query(limit: Annotated[int, Query()]) -> None:
        del limit

    @app.get("/repeated")
    async def repeated(ids: Annotated[list[int], Query()]) -> None:
        del ids

    @app.get("/header")
    async def header(request_id: Annotated[str, Header(alias="X-Request-ID")]) -> None:
        del request_id

    @app.get("/cookie")
    async def cookie(session: Annotated[str, Cookie()]) -> None:
        del session

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    return app


@pytest.mark.parametrize(
    ("method", "path", "kwargs", "expected"),
    [
        (
            "post",
            "/body",
            {"json": {"count": "private input"}},
            {
                "path": ["body", "count"],
                "code": "invalid_integer",
                "message": "Expected an integer",
            },
        ),
        (
            "get",
            "/path/not-an-int",
            {},
            {
                "path": ["path", "item_id"],
                "code": "invalid_integer",
                "message": "Expected an integer",
            },
        ),
        (
            "get",
            "/query",
            {},
            {
                "path": ["query", "limit"],
                "code": "required",
                "message": "Field required",
            },
        ),
        (
            "get",
            "/repeated?ids=1&ids=private input",
            {},
            {
                "path": ["query", "ids", 1],
                "code": "invalid_integer",
                "message": "Expected an integer",
            },
        ),
        (
            "get",
            "/header",
            {},
            {
                "path": ["header", "X-Request-ID"],
                "code": "required",
                "message": "Field required",
            },
        ),
        (
            "get",
            "/cookie",
            {},
            {
                "path": ["cookie", "session"],
                "code": "required",
                "message": "Field required",
            },
        ),
    ],
)
def test_validation_location_is_stable_and_private_input_is_omitted(
    method: str,
    path: str,
    kwargs: dict[str, Any],
    expected: dict[str, object],
) -> None:
    with TestClient(make_app()) as client:
        response = client.request(method, path, **kwargs)
    problem = response.json()

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert problem["code"] == "validation_error"
    assert problem["issues"] == [expected]
    assert "private input" not in response.text
