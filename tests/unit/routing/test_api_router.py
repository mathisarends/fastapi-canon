import inspect
import subprocess
import sys
from collections.abc import Callable
from typing import Any, Unpack, get_args, get_type_hints, is_typeddict

import pytest
from fastapi import APIRouter

from fastapi_canon import (
    APIRouteKwargs,
    Background,
    CanonResponse,
    IncludeRouterKwargs,
    RouteKwargs,
    Router,
    RouterKwargs,
    SocketRouteKwargs,
    StreamRouteKwargs,
    WebSocket,
    WebSocketKwargs,
    gate,
)
from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing.http import (
    FastAPIRouterKwargs,
    NativeAPIRouteKwargs,
    NativeRouteKwargs,
)
from fastapi_canon.websockets import SocketProtocol


def test_core_router_import_keeps_transports_lazy() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from fastapi_canon import Router, APIRouteKwargs, WebSocketKwargs, SocketRouteKwargs, StreamRouteKwargs, IncludeRouterKwargs, RouteKwargs, RouterKwargs; "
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


@pytest.mark.parametrize(
    ("kwargs", "callable_"),
    [
        (RouterKwargs, Router.__init__),
        (APIRouteKwargs, Router.api_route),
        (IncludeRouterKwargs, Router.include_router),
        (WebSocketKwargs, WebSocket.__init__),
        (SocketRouteKwargs, Router.socket),
        (StreamRouteKwargs, Router.stream),
        *(
            (RouteKwargs, getattr(Router, name))
            for name in (
                "get",
                "put",
                "post",
                "delete",
                "options",
                "head",
                "patch",
                "trace",
            )
        ),
    ],
)
def test_kwargs_cover_all_forwarded_keywords(
    kwargs: type, callable_: Callable[..., Any]
) -> None:
    annotations = get_type_hints(
        callable_,
        localns={
            "WebSocket": WebSocket,
            "SocketProtocol": SocketProtocol,
            "CanonResponse": CanonResponse,
            "AnyError": AnyError,
            **{p.__name__: p for p in getattr(callable_, "__type_params__", ())},
        },
    )
    forwarded = next(
        p
        for p in inspect.signature(callable_).parameters.values()
        if p.kind is inspect.Parameter.VAR_KEYWORD
    )
    (unpacked,) = get_args(annotations[forwarded.name])
    explicit = _keywords(callable_) - {"path", "router"}
    assert set(kwargs.__annotations__) == explicit | set(unpacked.__annotations__)
    assert is_typeddict(kwargs)
    assert not vars(kwargs)["__required_keys__"]


@pytest.mark.parametrize("decorator", [Router.stream, Router.socket])
def test_socket_handlers_support_admission(decorator: Callable[..., Any]) -> None:
    assert {"raises", "requires"} <= _keywords(decorator)
    assert "dependencies" not in _keywords(decorator)


def test_typed_wrappers_forward_canon_and_native_settings() -> None:
    def connection(**options: Unpack[WebSocketKwargs]) -> WebSocket:
        return WebSocket("/session", **options)

    def socket(router: Router, **options: Unpack[SocketRouteKwargs]) -> None:
        router.socket("/events", **options)

    def stream(router: Router, **options: Unpack[StreamRouteKwargs]) -> None:
        router.stream("/download", **options)

    def build(**options: Unpack[RouterKwargs]) -> Router:
        return Router(**options)

    def route(router: Router, **options: Unpack[RouteKwargs]) -> None:
        router.get("/me", **options)(lambda: "Ada")

    router = build(
        namespace="users",
        websocket=connection(session=True, version=2),
        include=[Router()],
    )
    socket(router, protocol=None, version=2)
    stream(router, media_type="audio/wav", requires=[])
    route(
        router, raises=[], requires=[], response=CanonResponse.json(), summary="Profile"
    )
    assert router.routes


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
        (Background().task, "@background.task()"),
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
