from collections.abc import Callable
from typing import cast

import pytest
from fastapi import (
    APIRouter,
    FastAPI,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exceptions import RequestValidationError, WebSocketRequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from fastapi_canon import Error
from fastapi_canon.error.registry import ErrorRegistry
from fastapi_canon.errors import ErrorConfigurationError


class DomainError(Exception):
    pass


class SessionNotFound(DomainError):
    pass


class SessionExpired(DomainError):
    pass


def make_error(
    exception: type[Exception] = SessionNotFound,
    *,
    detail: object = None,
    headers: object = None,
) -> Error[Exception]:
    factory = cast("Callable[..., Error[Exception]]", Error)
    return factory(
        error=exception,
        status=404,
        code="session_not_found",
        title="Session not found",
        detail=detail,
        headers=headers,
    )


def make_registry(*errors: Error[Exception]) -> ErrorRegistry:
    return ErrorRegistry(
        errors=list(errors), type_base="https://api.example.com/problems"
    )


def test_installed_domain_handler_returns_problem_details() -> None:
    error = make_error(
        detail="The requested session does not exist.",
        headers={"Retry-After": "10"},
    )
    registry = make_registry(error)
    app = FastAPI()

    @app.get("/session")
    async def session() -> None:
        raise SessionNotFound

    registry.install(app)
    with TestClient(app) as client:
        response = client.get("/session")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["retry-after"] == "10"
    assert response.json() == {
        "type": "https://api.example.com/problems/session_not_found",
        "title": "Session not found",
        "status": 404,
        "code": "session_not_found",
        "detail": "The requested session does not exist.",
    }


def test_typed_extensions_are_rendered_with_serialization_aliases() -> None:
    class ItemFields(BaseModel):
        item_id: int = Field(serialization_alias="itemId")

    missing = Error(
        error=KeyError,
        status=404,
        code="missing_item",
        extensions_model=ItemFields,
        extensions=lambda _: ItemFields(item_id=5),
    )
    app = FastAPI()

    @app.get("/items")
    async def items() -> None:
        raise KeyError("item")

    ErrorRegistry(errors=[missing], type_base="https://example.test/problems").install(
        app
    )
    with TestClient(app) as client:
        response = client.get("/items")

    assert response.status_code == 404
    assert response.json()["code"] == "missing_item"
    assert response.json()["itemId"] == 5


def test_domain_callback_failure_returns_safe_internal_problem() -> None:
    def broken_detail(_exception: Exception) -> str:
        raise RuntimeError("secret mapping failure")

    registry = make_registry(make_error(detail=broken_detail))
    app = FastAPI()

    @app.get("/session")
    async def session() -> None:
        raise SessionNotFound

    registry.install(app)
    with TestClient(app) as client:
        response = client.get("/session")

    assert response.status_code == 500
    assert response.json() == {
        "type": "https://api.example.com/problems/internal_error",
        "title": "Internal Server Error",
        "status": 500,
        "code": "internal_error",
    }
    assert "secret" not in response.text


@pytest.mark.parametrize(
    ("status", "detail", "expected_title", "has_detail"),
    [
        (401, "Authentication required", "Unauthorized", True),
        (418, {"unsafe": "structured"}, "I'm a Teapot", False),
        (499, "Custom status", "HTTP Error", True),
    ],
)
def test_http_exceptions_are_normalized_without_structured_detail(
    status: int, detail: object, expected_title: str, has_detail: bool
) -> None:
    app = FastAPI()

    @app.get("/failure")
    async def failure() -> None:
        raise HTTPException(
            status_code=status,
            detail=detail,
            headers={"WWW-Authenticate": "Bearer"},
        )

    make_registry().install(app)
    with TestClient(app) as client:
        response = client.get("/failure")

    assert response.status_code == status
    assert response.json()["type"] == "about:blank"
    assert response.json()["title"] == expected_title
    assert ("detail" in response.json()) is has_detail
    assert response.headers["www-authenticate"] == "Bearer"


class RequestBody(BaseModel):
    value: int = Field(alias="a/b~c")


def test_request_validation_preserves_literal_path_segments_without_input() -> None:
    app = FastAPI()

    @app.post("/body")
    async def body(payload: RequestBody) -> None:
        del payload

    make_registry().install(app)
    with TestClient(app) as client:
        response = client.post("/body", json={"a/b~c": "secret"})

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    error = response.json()["issues"][0]
    assert error == {
        "path": ["body", "a/b~c"],
        "message": "Expected an integer",
        "code": "invalid_integer",
    }
    assert "input" not in error
    assert "secret" not in response.text


def test_request_validation_identifies_query_parameter() -> None:
    app = FastAPI()

    @app.get("/query")
    async def query(limit: int = Query()) -> None:
        del limit

    make_registry().install(app)
    with TestClient(app) as client:
        response = client.get("/query")

    assert response.status_code == 422
    assert response.json()["issues"][0] == {
        "code": "required",
        "message": "Field required",
        "path": ["query", "limit"],
    }


class Password(BaseModel):
    value: str

    @field_validator("value")
    @classmethod
    def validate_password(cls, value: str) -> str:
        raise ValueError(f"Rejected input: {value}")


def test_request_validation_never_echoes_a_validator_exception() -> None:
    app = FastAPI()

    @app.post("/passwords")
    async def passwords(body: list[Password]) -> None:
        del body

    make_registry().install(app)
    with TestClient(app) as client:
        response = client.post("/passwords", json=[{"value": "private-token"}])

    assert "private-token" not in response.text
    assert response.json()["issues"] == [
        {
            "path": ["body", 0, "value"],
            "code": "invalid_value",
            "message": "Invalid value",
        }
    ]


def test_response_validation_is_a_safe_internal_problem() -> None:
    app = FastAPI()

    @app.get("/invalid", response_model=int)
    async def invalid() -> object:
        return object()

    make_registry().install(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/invalid")

    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "validation" not in response.text.lower()


def test_unhandled_exception_is_a_safe_internal_problem() -> None:
    app = FastAPI()

    @app.get("/failure")
    async def failure() -> None:
        raise RuntimeError("database password")

    make_registry().install(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/failure")

    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "password" not in response.text


def test_install_is_idempotent_for_same_registry() -> None:
    registry = make_registry()
    app = FastAPI()

    registry.install(app)
    handlers = dict(app.exception_handlers)
    registry.install(app)

    assert app.exception_handlers == handlers


def test_install_rejects_different_registry() -> None:
    app = FastAPI()
    make_registry().install(app)

    with pytest.raises(ErrorConfigurationError, match="different error catalog"):
        make_registry().install(app)


def test_install_rejects_cached_openapi() -> None:
    app = FastAPI()
    app.openapi()

    with pytest.raises(ErrorConfigurationError, match="before generating"):
        make_registry().install(app)


def test_install_requires_type_base_for_builtin_normalization() -> None:
    with pytest.raises(ErrorConfigurationError, match="type_base"):
        ErrorRegistry(errors=[]).install(FastAPI())


def test_install_rejects_custom_domain_handler() -> None:
    app = FastAPI()

    @app.exception_handler(SessionNotFound)
    async def custom_handler(_request: object, _exception: Exception) -> JSONResponse:
        return JSONResponse({})

    with pytest.raises(ErrorConfigurationError, match="SessionNotFound"):
        make_registry(make_error()).install(app)


@pytest.mark.parametrize(
    "exception_class",
    [
        StarletteHTTPException,
        RequestValidationError,
        WebSocketRequestValidationError,
        Exception,
    ],
)
def test_install_rejects_custom_framework_handler(
    exception_class: type[Exception],
) -> None:
    app = FastAPI()

    async def custom_handler(_request: object, _exception: Exception) -> JSONResponse:
        return JSONResponse({})

    app.add_exception_handler(
        exception_class,
        cast("Callable[[object, Exception], JSONResponse]", custom_handler),
    )

    with pytest.raises(ErrorConfigurationError):
        make_registry().install(app)


def test_openapi_rejects_error_response_missing_from_application_registry() -> None:
    missing = make_error()
    feature_registry = ErrorRegistry(errors=[missing], name="sessions")
    router = APIRouter()

    @router.get("/sessions", responses=feature_registry.responses(missing))
    async def endpoint() -> None:
        return None

    app = FastAPI()
    app.include_router(router)
    application_registry = ErrorRegistry(
        errors=[], type_base="https://example.test/problems"
    )

    application_registry.install(app)
    with pytest.raises(
        ErrorConfigurationError,
        match="exact definition is missing",
    ):
        app.openapi()


def test_install_accepts_route_from_merged_feature_registry() -> None:
    missing = make_error()
    feature_registry = ErrorRegistry(errors=[missing], name="sessions")
    router = APIRouter()

    @router.get("/sessions", responses=feature_registry.responses(missing))
    async def endpoint() -> None:
        raise SessionNotFound

    app = FastAPI()
    app.include_router(router)
    application_registry = ErrorRegistry.merge(
        feature_registry,
        type_base="https://example.test/problems",
    )

    application_registry.install(app)

    with TestClient(app) as client:
        response = client.get("/sessions")

    assert response.status_code == 404
    assert response.json() == {
        "type": "https://example.test/problems/session_not_found",
        "title": "Session not found",
        "status": 404,
        "code": "session_not_found",
    }
    schema = app.openapi()["components"]["schemas"]["SessionNotFoundProblem"]
    assert schema["properties"]["type"]["const"] == response.json()["type"]


def test_disabling_validation_problems_still_redacts_default_socket_denials() -> None:
    app = FastAPI()

    @app.websocket("/events")
    async def events(socket: WebSocket, token: int) -> None:
        pytest.fail("invalid inputs should block the handshake")

    make_registry().install(app, include_validation_errors=False)
    with (
        TestClient(app) as client,
        pytest.raises(WebSocketDisconnect) as denied,
        client.websocket_connect("/events?token=sensitive-token"),
    ):
        pytest.fail("the handshake was accepted")
    assert (denied.value.code, denied.value.reason) == (1008, "validation_error")
