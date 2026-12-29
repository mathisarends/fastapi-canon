import inspect
import subprocess
import sys
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.sse import EventSourceResponse

from fastapi_canon import Background, CanonResponse, Router, WebSocket, gate
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing.http import (
    FastAPIRouterKwargs,
    IncludeRouterKwargs,
    NativeAPIRouteKwargs,
    NativeRouteKwargs,
)


def test_core_router_import_keeps_transports_lazy() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from fastapi_canon import Router; "
            "router = Router(); "
            "assert 'fastapi_canon.sse.streams' not in sys.modules; "
            "assert 'fastapi_canon.websockets' not in sys.modules; "
            "assert 'jinja2' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_router_rejects_a_websocket_of_another_type() -> None:
    with pytest.raises(ConfigurationError, match="expects a WebSocket"):
        Router(websocket=object())  # type: ignore[arg-type]  # Invalid argument under test.


@pytest.mark.parametrize("decorator", [Router.stream, Router.socket])
def test_socket_handlers_support_admission(decorator: Callable[..., Any]) -> None:
    assert {"raises", "requires"} <= _keywords(decorator)
    assert "dependencies" not in _keywords(decorator)


def test_http_idempotence_requires_an_explicit_boolean() -> None:
    options: dict[str, Any] = {"idempotent": "false"}
    with pytest.raises(ConfigurationError, match="idempotent"):
        Router().put("/", **options)
    with pytest.raises(ConfigurationError, match="idempotent"):
        Router().put("/", openapi_extra={"x-canon-idempotent": True})


@pytest.mark.parametrize("method", ["get", "post", "api_route"])
def test_http_declarations_direct_event_streams_to_sse(method: str) -> None:
    router = Router()
    with pytest.raises(ConfigurationError, match=f"router.sse.{method}"):
        getattr(router, method)("/", response_class=EventSourceResponse)
    assert router.routes == []


def test_sse_rejects_non_event_response_classes() -> None:
    options: dict[str, Any] = {"response_class": JSONResponse}
    with pytest.raises(ConfigurationError, match="EventSourceResponse"):
        Router().sse.post("/", **options)


def test_event_streams_cannot_opt_in_to_http_retries() -> None:
    options: dict[str, Any] = {"idempotent": True}
    with pytest.raises(ConfigurationError, match="idempotent"):
        Router().sse.get("/", **options)


def test_router_accepts_canon_and_native_settings() -> None:
    router = Router(
        namespace="users",
        websocket=WebSocket("/session", session=True, version=2),
        include=[Router()],
    )
    router.socket("/events", protocol=None, version=2)
    router.stream("/download", media_type="audio/wav", requires=[])
    router.get(
        "/me", raises=[], requires=[], response=CanonResponse.json(), summary="Profile"
    )(lambda: "Ada")
    assert any(
        isinstance(route, APIRoute)
        and route.path == "/me"
        and route.summary == "Profile"
        for route in router.routes
    )


def test_native_decorator_remains_available_beside_the_websocket_option() -> None:
    assert callable(Router().websocket)
    assert callable(Router(websocket=WebSocket("/session")).websocket)


def test_websocket_path_is_bound_once() -> None:
    options: dict[str, Any] = {"path": "/other"}
    with pytest.raises(TypeError, match="path"):
        WebSocket("/session", **options)


@pytest.mark.parametrize(
    "name",
    [
        "strict_errors",
        "resolver",
        "hooks",
        "before_accept",
        "error_mapper",
        "context",
        "dependencies",
    ],
)
def test_adapter_options_are_rejected_before_registration(name: str) -> None:
    options: dict[str, Any] = {name: None}
    with pytest.raises(ConfigurationError, match=name):
        WebSocket("/session", **options)


@pytest.mark.parametrize(
    "options,function",
    [
        (FastAPIRouterKwargs, APIRouter.__init__),
        (IncludeRouterKwargs, APIRouter.include_router),
        (NativeRouteKwargs, APIRouter.get),
        (NativeAPIRouteKwargs, APIRouter.api_route),
    ],
)
def test_http_options_match_fastapi(
    options: type, function: Callable[..., Any]
) -> None:
    assert set(options.__annotations__) == _keywords(function) - {"path", "router"}


def _keywords(function: Callable[..., Any]) -> set[str]:
    parameters = inspect.signature(function).parameters.values()
    return {
        parameter.name
        for parameter in parameters
        if parameter.kind is inspect.Parameter.KEYWORD_ONLY
        or (
            parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
            and parameter.name != "self"
        )
    }


@pytest.mark.parametrize(
    ("declaration", "usage"),
    [
        (Router().ws.method, "@router.ws.method()"),
        (Router().ws.stream, "@router.ws.stream()"),
        (Router().mcp.tool, "@router.mcp.tool()"),
        (Router().mcp.prompt, "@router.mcp.prompt()"),
        (Router().mcp.resource, "@router.mcp.resource("),
        (Router().socket, "@router.socket("),
        (Router().stream, "@router.stream("),
        (Background().listener, "@background.listener()"),
        (gate, "@gate()"),
    ],
)
def test_missing_parentheses_suggest_a_valid_declaration(
    declaration: Callable[..., object], usage: str
) -> None:
    async def handler() -> str:
        return "value"

    with pytest.raises(ConfigurationError) as caught:
        declaration(handler)
    assert usage in str(caught.value)


@pytest.mark.parametrize(
    "operation",
    [Router().ws.method, Router().ws.stream, Router().mcp.tool, Router().mcp.prompt],
)
def test_positional_name_suggests_the_keyword(operation: Callable[..., object]) -> None:
    with pytest.raises(ConfigurationError, match="name="):
        operation("read")


@pytest.mark.parametrize(
    "invalid", [5, "invalid", [5], [{}]], ids=["scalar", "string", "entry", "mapping"]
)
def test_invalid_include_is_a_configuration_error(invalid: Any) -> None:
    with pytest.raises(ConfigurationError, match="include"):
        Router(include=invalid)


def test_include_router_rejects_non_routers_before_accessing_routes() -> None:
    invalid: Any = 5
    with pytest.raises(ConfigurationError, match="router"):
        Router().include_router(invalid)


@pytest.mark.parametrize(
    "invalid", [5, "invalid", [5], [{}]], ids=["scalar", "string", "entry", "mapping"]
)
@pytest.mark.parametrize("kind", ["method", "stream", "connection"])
def test_invalid_websocket_error_declarations_fail_at_declaration(
    kind: str,
    invalid: Any,
) -> None:
    with pytest.raises(ConfigurationError, match="raises"):
        if kind == "connection":
            WebSocket(raises=invalid)
        else:
            getattr(Router().ws, kind)(raises=invalid)
