import asyncio
from collections.abc import AsyncIterator
from typing import Annotated, Any

import pytest
from fastapi import Body, FastAPI, Form, Request, UploadFile
from httpx import ASGITransport, AsyncClient
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from fastapi_canon import (
    Application,
    BinaryBody,
    Error,
    ErrorOptions,
    Feature,
    Router,
)


async def _chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


def _upload_app(
    *,
    router_options: dict[str, Any] | None = None,
    route_options: dict[str, Any] | None = None,
    include_options: dict[str, Any] | None = None,
    app_options: dict[str, Any] | None = None,
) -> FastAPI:
    files = Router(**(router_options or {}))

    @files.put("/files", **(route_options or {}))
    async def upload(
        chunks: Annotated[AsyncIterator[bytes], BinaryBody("application/octet-stream")],
    ) -> int:
        return sum([len(chunk) async for chunk in chunks])

    root = Router()
    root.include_router(files, **(include_options or {}))
    return Application(features=(Feature(name="files", routers=[root]),)).build(
        FastAPI(**(app_options or {}))
    )


@pytest.mark.parametrize(
    "declaration",
    ["router_options", "route_options", "include_options", "app_options"],
)
async def test_body_over_the_limit_matches_the_canon_problem_contract(
    declaration: str,
) -> None:
    app = _upload_app(**{declaration: {"max_body_size": 8}})
    async with (
        asyncio.timeout(5),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        accepted = await client.put("/files", content=_chunks(b"x" * 8))
        streamed = await client.put("/files", content=_chunks(b"x" * 8, b"x"))
        fixed = await client.put("/files", content=b"x" * 9)

    declared = app.openapi()["paths"]["/files"]["put"]["responses"]["413"]["content"]
    assert declared == {
        "application/problem+json": {
            "schema": {"$ref": "#/components/schemas/Http413Problem"}
        }
    }
    assert accepted.json() == 8
    assert streamed.status_code == fixed.status_code == 413
    assert streamed.headers["content-type"] == fixed.headers["content-type"]
    assert fixed.headers["content-type"] == "application/problem+json"
    assert streamed.json() == fixed.json()
    assert fixed.json()["code"] == "http_413"


def test_body_limit_leaves_other_operations_and_plain_text_errors_undocumented() -> (
    None
):
    router = Router()

    @router.post("/limited", max_body_size=8)
    async def limited() -> None: ...

    @router.post("/unlimited")
    async def unlimited() -> None: ...

    def responses(errors: ErrorOptions) -> dict[str, Any]:
        app = Application(
            features=[Feature(name="files", routers=[router])], errors=errors
        ).build(FastAPI())
        return {
            path: set(item["post"]["responses"])
            for path, item in app.openapi()["paths"].items()
        }

    assert responses(ErrorOptions()) == {
        "/limited": {"200", "413", "500"},
        "/unlimited": {"200", "500"},
    }
    assert responses(ErrorOptions(include_http_exceptions=False)) == {
        "/limited": {"200", "500"},
        "/unlimited": {"200", "500"},
    }


@pytest.mark.parametrize(
    "limits",
    [({"max_body_size": 8}, {}), ({}, {"max_body_size": 8})],
    ids=["app", "router"],
)
def test_enclosing_limit_documents_413_only_where_a_body_is_accepted(
    limits: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    app_options, router_options = limits
    router = Router(**router_options)

    @router.get("/notes")
    async def notes() -> list[str]: ...

    @router.get("/search", max_body_size=4)
    async def search() -> list[str]: ...

    @router.post("/json")
    async def json(title: Annotated[str, Body()]) -> None: ...

    @router.post("/form")
    async def form(title: Annotated[str, Form()]) -> None: ...

    @router.post("/file")
    async def file(upload: UploadFile) -> None: ...

    app = Application(features=[Feature(name="notes", routers=[router])]).build(
        FastAPI(**app_options)
    )
    document = app.openapi()
    documented = {
        path
        for path, item in document["paths"].items()
        for operation in item.values()
        if "413" in operation["responses"]
    }
    assert documented == {"/search", "/json", "/form", "/file"}
    assert "x-fastapi-canon-body-limit" not in str(document)


class _ArchiveTooLarge(Exception):
    pass


_archive_too_large = Error(
    error=_ArchiveTooLarge, status=413, code="archive_too_large", title="Too large"
)


_LIMIT_SCHEMA = {"$ref": "#/components/schemas/Http413Problem"}
_JOINED_SCHEMAS = [
    {"$ref": f"#/components/schemas/{_archive_too_large.effective_schema_name}"},
    _LIMIT_SCHEMA,
]


def _limited_schema(**declared: Any) -> dict[str, Any]:
    router = Router()

    @router.post("/files", max_body_size=8, **declared)
    async def upload() -> None: ...

    app = Application(features=[Feature(name="files", routers=[router])]).build(
        FastAPI()
    )
    response = app.openapi()["paths"]["/files"]["post"]["responses"]["413"]
    schema: dict[str, Any] = response["content"]["application/problem+json"]["schema"]
    return schema


@pytest.mark.parametrize(
    "declared",
    [{"http_statuses": [413]}, {"responses": {413: {"description": "Too big"}}}],
    ids=["http-status", "native-response"],
)
def test_body_limit_keeps_one_schema_beside_a_declared_413(
    declared: dict[str, Any],
) -> None:
    assert _limited_schema(**declared) == _LIMIT_SCHEMA


def _declared_413(**media: Any) -> dict[str, Any]:
    router = Router()
    content = {"application/problem+json": media}

    @router.post(
        "/files",
        max_body_size=8,
        responses={413: {"description": "Too big", "content": content}},
    )
    async def upload() -> None: ...

    app = Application(features=[Feature(name="files", routers=[router])]).build(
        FastAPI()
    )
    response = app.openapi()["paths"]["/files"]["post"]["responses"]["413"]
    exported: dict[str, Any] = response["content"]["application/problem+json"]
    return exported


def test_declared_413_example_gains_the_problem_schema() -> None:
    example = {"code": "oversize"}
    assert _declared_413(example=example) == {
        "example": example,
        "schema": _LIMIT_SCHEMA,
    }


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "required": ["limit"]},
        {"$ref": "#/components/schemas/InternalServerProblem"},
    ],
    ids=["inline", "reference"],
)
def test_declared_413_schema_stays_as_written(schema: dict[str, Any]) -> None:
    assert _declared_413(schema=schema) == {"schema": schema}


@pytest.mark.parametrize("http_statuses", [[], [413]], ids=["automatic", "repeated"])
def test_body_limit_joins_a_domain_error_with_status_413(
    http_statuses: list[int],
) -> None:
    schema = _limited_schema(raises=[_archive_too_large], http_statuses=http_statuses)
    assert schema["oneOf"] == _JOINED_SCHEMAS


async def test_form_limits_reject_extra_fields_with_a_canon_problem() -> None:
    router = Router()

    @router.post("/notes", form_limits={"max_fields": 1})
    async def note(title: Annotated[str, Form()]) -> str:
        return title

    app = Application(features=(Feature(name="notes", routers=[router]),)).build(
        FastAPI()
    )
    async with (
        asyncio.timeout(5),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        accepted = await client.post("/notes", data={"title": "a"})
        rejected = await client.post("/notes", data={"title": "a", "extra": "b"})

    assert accepted.json() == "a"
    assert rejected.status_code == 400
    assert rejected.headers["content-type"] == "application/problem+json"
    assert rejected.json()["code"] == "http_400"


async def test_chunked_body_read_in_middleware_returns_a_problem() -> None:
    async def read_body(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        await request.body()
        return await call_next(request)

    app = Application(
        features=[], middleware=[Middleware(BaseHTTPMiddleware, dispatch=read_body)]
    ).build(FastAPI(max_body_size=4))
    async with (
        asyncio.timeout(5),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        response = await client.post("/", content=_chunks(b"12", b"345"))
    assert response.status_code == 413
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "http_413"


async def test_announced_body_read_in_middleware_returns_a_problem() -> None:
    async def read_body(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        await request.body()
        return await call_next(request)

    app = Application(
        features=[], middleware=[Middleware(BaseHTTPMiddleware, dispatch=read_body)]
    ).build(FastAPI(max_body_size=4))
    async with (
        asyncio.timeout(5),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        response = await client.post("/", content=b"12345")
    assert response.status_code == 413
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "http_413"


async def test_route_limit_replaces_the_application_limit_behind_middleware() -> None:
    async def forward(request: Request, call_next: RequestResponseEndpoint) -> Response:
        return await call_next(request)

    files = Router()

    @files.put("/files", max_body_size=16)
    async def upload(
        chunks: Annotated[AsyncIterator[bytes], BinaryBody("application/octet-stream")],
    ) -> int:
        return sum([len(chunk) async for chunk in chunks])

    app = Application(
        features=[Feature(name="files", routers=[files])],
        middleware=[Middleware(BaseHTTPMiddleware, dispatch=forward)],
    ).build(FastAPI(max_body_size=4))
    async with (
        asyncio.timeout(5),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        announced = await client.put("/files", content=b"12345678")
        chunked = await client.put("/files", content=_chunks(b"1234", b"5678"))
    assert announced.json() == 8
    assert chunked.json() == 8


async def test_body_read_below_another_middleware_returns_a_problem() -> None:
    async def forward(request: Request, call_next: RequestResponseEndpoint) -> Response:
        return await call_next(request)

    async def read_body(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        await request.body()
        return await call_next(request)

    app = Application(
        features=[],
        middleware=[
            Middleware(BaseHTTPMiddleware, dispatch=forward),
            Middleware(BaseHTTPMiddleware, dispatch=read_body),
        ],
    ).build(FastAPI(max_body_size=4))
    async with (
        asyncio.timeout(5),
        AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
    ):
        response = await client.post("/", content=_chunks(b"12", b"345"))
    assert response.status_code == 413
    assert response.json()["code"] == "http_413"
