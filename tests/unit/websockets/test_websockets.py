import importlib.util

import fastapi_canon.websockets
import pytest
from fastapi_canon import WebSocketNamespace
from fastapi_canon.websockets.definition import RpcDefinition
from fastapi_canon.websockets.server import RpcServer


def test_facade_exports_only_names_that_handlers_and_middleware_use() -> None:
    names = {
        "BinaryInput",
        "BinaryOutput",
        "Connection",
        "ConnectionClose",
        "ConnectionExpiry",
        "ConnectionOutcome",
        "ConnectionScope",
        "Drain",
        "Limits",
        "MessageType",
        "Middleware",
        "RequestOutcome",
        "RequestScope",
        "Socket",
        "SocketMessage",
        "SocketProtocol",
        "StreamOutcome",
        "StreamScope",
    }
    assert set(fastapi_canon.websockets.__all__) == names
    exported = {name for name in vars(fastapi_canon.websockets) if name[0].isupper()}
    assert exported == names


def test_channel_has_no_legacy_decorator_aliases() -> None:
    channel = WebSocketNamespace()
    assert not hasattr(channel, "child")
    assert not hasattr(channel, "include_channel")
    assert not hasattr(channel, "rpc")
    assert not hasattr(channel, "push")
    assert not hasattr(channel, "event")


def test_servers_are_created_by_an_app() -> None:
    with pytest.raises(TypeError, match="created by Canon"):
        RpcServer()


@pytest.mark.parametrize("name", ["dishka", "opentelemetry"])
def test_integrations_have_no_legacy_module_aliases(name: str) -> None:
    assert (
        importlib.util.find_spec(f"fastapi_canon.websockets.adapters.{name}")
        is not None
    )
    assert importlib.util.find_spec(f"fastapi_canon.websockets.{name}") is None


def test_observer_module_is_removed():
    assert importlib.util.find_spec("fastapi_canon.websockets.observer") is None


@pytest.mark.parametrize("factory", ["service", "channel", "endpoint"])
def test_observer_registration_is_removed(factory):
    channel = WebSocketNamespace("test")
    with pytest.raises(TypeError, match="observer"):
        if factory == "service":
            RpcDefinition(observer=object())
        elif factory == "channel":
            WebSocketNamespace("test", observer=object())
        else:
            RpcDefinition().socket("/rpc", namespaces=[channel], observer=object())
