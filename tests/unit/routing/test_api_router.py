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


def test_router_rejects_a_websocket_of_another_type() -> None:
    with pytest.raises(ConfigurationError, match="expects a WebSocket"):
        Router(websocket=object())  # type: ignore[arg-type]  # Invalid argument under test.


def test_router_and_websocket_declarations_share_their_mount_options() -> None:
    admission = {"raises", "requires"}
    declared = set(SocketDeclarationOptions.__annotations__)

    assert set(WebSocketOptions.__annotations__) == declared - admission
    for decorator in (Router.stream, Router.socket):
        assert admission <= _keywords(decorator)
        assert "dependencies" not in _keywords(decorator)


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
