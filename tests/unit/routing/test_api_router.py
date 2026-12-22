import inspect
import subprocess
import sys
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import APIRouter

from fastapi_canon import (
    APIRouteOptions,
    IncludeRouterOptions,
    RouteOptions,
    Router,
    WebSocket,
    WebSocketOptions,
)
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing.http import FastAPIRouterOptions
from fastapi_canon.websockets.options import SocketDeclarationOptions


def test_core_router_import_keeps_transports_lazy() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from fastapi_canon import Router, APIRouteOptions, WebSocketOptions, IncludeRouterOptions, RouteOptions; "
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


def test_invalid_endpoint_does_not_change_routes() -> None:
    router = Router()
    with pytest.raises(ConfigurationError, match="WebSocket"):
        router.include_websocket(object())  # type: ignore[arg-type]  # Invalid argument under test.
    assert router.routes == []


def test_router_and_websocket_declarations_share_their_mount_options() -> None:
    admission = {"raises", "requires"}
    declared = set(SocketDeclarationOptions.__annotations__) - {"connection"}

    assert set(WebSocketOptions.__annotations__) == declared - admission
    for decorator in (Router.stream, Router.socket):
        assert admission <= _keywords(decorator)
        assert "dependencies" not in _keywords(decorator)


def test_native_decorator_remains_available_without_router_options() -> None:
    assert callable(Router().websocket)
    with pytest.raises(TypeError, match="websocket"):
        Router(websocket=object())  # type: ignore[call-arg]  # Removed keyword.


@pytest.mark.parametrize(
    "name",
    [
        "path",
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
    router = Router()
    options: dict[str, Any] = {name: None}
    with pytest.raises(TypeError, match=name):
        router.include_websocket(WebSocket("/session", **options))
    assert router.routes == []


@pytest.mark.parametrize(
    "options,function",
    [
        (FastAPIRouterOptions, APIRouter.__init__),
        (IncludeRouterOptions, APIRouter.include_router),
        (RouteOptions, APIRouter.get),
        (APIRouteOptions, APIRouter.api_route),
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
