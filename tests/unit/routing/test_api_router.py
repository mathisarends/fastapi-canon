import inspect
import subprocess
import sys
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import APIRouter as FastAPIRouter

from fastapi_canon import (
    APIRouteOptions,
    APIRouter,
    ChannelOptions,
    IncludeRouterOptions,
    RouteOptions,
)
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing.http import FastAPIRouterOptions
from fastapi_canon.websockets import WebSocketChannel
from fastapi_canon.websockets.adapters.fastapi import CanonWebSocketRouter


def test_core_router_import_keeps_transports_lazy() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from fastapi_canon import APIRouter, APIRouteOptions, ChannelOptions, IncludeRouterOptions, RouteOptions; "
            "router = APIRouter(); "
            "assert 'fastapi_canon.sse.canon' not in sys.modules; "
            "assert 'fastapi_canon.websockets' not in sys.modules; "
            "assert 'jinja2' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_invalid_channel_does_not_change_routes() -> None:
    router = APIRouter()
    with pytest.raises(ConfigurationError, match="WebSocketChannel"):
        router.include_channel(object(), path="/session")  # type: ignore[arg-type]  # Invalid argument under test.
    assert router.routes == []


def test_channel_options_expose_only_common_mount_settings() -> None:
    low_level = {"resolver", "hooks", "before_accept", "error_mapper"}
    accepted = _keywords(CanonWebSocketRouter.__init__) - {"path", "channels", "prefix"}
    assert set(ChannelOptions.__annotations__) == accepted - low_level


def test_native_decorator_remains_available_without_router_options() -> None:
    assert callable(APIRouter().websocket)
    with pytest.raises(TypeError, match="websocket"):
        APIRouter(websocket=object())  # type: ignore[call-arg]  # Removed keyword.


@pytest.mark.parametrize(
    "name", ["strict_errors", "resolver", "hooks", "before_accept", "error_mapper"]
)
def test_adapter_options_are_rejected_before_registration(name: str) -> None:
    router = APIRouter()
    options: dict[str, Any] = {name: None}
    with pytest.raises(TypeError, match=name):
        router.include_channel(WebSocketChannel(), path="/session", **options)
    assert router.routes == []


@pytest.mark.parametrize(
    "options,function",
    [
        (FastAPIRouterOptions, FastAPIRouter.__init__),
        (IncludeRouterOptions, FastAPIRouter.include_router),
        (RouteOptions, FastAPIRouter.get),
        (APIRouteOptions, FastAPIRouter.api_route),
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
