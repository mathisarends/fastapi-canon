import importlib.util

import fastapi_canon.websockets
import pytest
from fastapi_canon.websockets import (
    RpcRejection,
    RpcServer,
    WebSocketChannel,
)
from fastapi_canon.websockets.definition import RpcDefinition


@pytest.mark.parametrize(
    "name",
    (
        "RpcChannel",
        "WebSocketPolicy",
        "WebSocketOptions",
        "RpcBinaryInput",
        "RpcBinaryOutput",
        "RpcConnection",
        "RpcConnectionExpiry",
        "RpcDisconnect",
        "RpcHandshake",
        "RpcLimits",
        "RpcMessageType",
        "RpcMiddleware",
        "RpcSocket",
        "RpcSocketMessage",
        "RpcSocketProtocol",
        "RpcEventOverflow",
        "RpcEventErrorPolicy",
        "RpcService",
        "RpcRouter",
        "RpcDefinition",
        "RpcRoutes",
        "create_router",
        "RpcFeatureDefinition",
        "RpcHandler",
        "RpcNotificationDefinition",
        "RpcApp",
        "OpenRpcContract",
        "OpenRpcServer",
        "ConnectionRejected",
        "feature",
        "event",
        "method",
        "notification",
        "RpcObserver",
        "RpcObserverLike",
        "RpcResponseContext",
        "RpcConnectionContext",
    ),
)
def test_removed_symbols_are_not_public(name: str) -> None:
    assert not hasattr(fastapi_canon.websockets, name)


def test_channel_has_no_legacy_decorator_aliases() -> None:
    channel = WebSocketChannel()
    assert not hasattr(channel, "rpc")
    assert not hasattr(channel, "push")
    assert not hasattr(channel, "event")


def test_servers_are_created_by_an_app() -> None:
    with pytest.raises(TypeError, match=r"WebSocketChannel.create_server"):
        RpcServer()


def test_authentication_rejections_are_public() -> None:
    assert RpcRejection.UNAUTHORIZED.value == "unauthorized"
    assert RpcRejection.FORBIDDEN.value == "forbidden"


@pytest.mark.parametrize("name", ["fastapi", "dishka", "opentelemetry"])
def test_integrations_have_no_legacy_module_aliases(name: str) -> None:
    assert (
        importlib.util.find_spec(f"fastapi_canon.websockets.adapters.{name}")
        is not None
    )
    assert importlib.util.find_spec(f"fastapi_canon.websockets.{name}") is None


def test_public_signature_types_are_exported() -> None:
    for name in (
        "WebSocket",
        "WebSocketChannel",
        "BinaryInput",
        "BinaryOutput",
        "Connection",
        "ConnectionExpiry",
        "Disconnect",
        "Handshake",
        "Limits",
        "MessageType",
        "Middleware",
        "Socket",
        "SocketMessage",
        "SocketProtocol",
        "RpcResolverLike",
        "RpcResponseMessage",
        "RpcProtocol",
        "RpcErrorBinding",
        "RpcErrorDeclaration",
    ):
        assert name in fastapi_canon.websockets.__all__


def test_observer_module_is_removed():
    assert importlib.util.find_spec("fastapi_canon.websockets.observer") is None


@pytest.mark.parametrize("factory", ["service", "channel", "endpoint"])
def test_observer_registration_is_removed(factory):
    channel = WebSocketChannel(namespace="test")
    with pytest.raises(TypeError, match="observer"):
        if factory == "service":
            RpcDefinition(observer=object())
        elif factory == "channel":
            channel.create_server(observer=object())
        else:
            RpcDefinition().socket("/rpc", channels=[channel], observer=object())
