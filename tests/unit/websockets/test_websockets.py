import importlib.util

import fastapi_canon.websockets
import pytest
from fastapi_canon.websockets import (
    RpcServer,
    WebSocketNamespace,
)
from fastapi_canon.websockets.definition import RpcDefinition


@pytest.mark.parametrize(
    "name",
    (
        "RpcChannel",
        "WebSocketChannel",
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
        "CanonWebSocketRouter",
        "RpcBeforeAccept",
        "RpcReject",
        "RpcRejection",
        "RpcRejectionDeclaration",
        "RpcRejectionMapper",
        "RpcRejections",
        "RpcResolver",
        "RpcResolverLike",
        "RpcResolverScope",
        "RpcErrorBinding",
        "RpcErrorDeclaration",
        "RpcErrorMapper",
        "RpcLookupError",
        "RequestMetadataError",
        "RpcError",
        "RpcErrorCode",
        "RpcInternalError",
        "RpcInvalidParamsError",
        "RpcInvalidRequestError",
        "RpcMethodNotFoundError",
        "RpcParseError",
        "RpcRequestCancelledError",
        "RpcRequestTimeoutError",
        "RpcServerShuttingDownError",
        "RpcValidationIssue",
        "ServeOptions",
        "call_scope",
        "error_message",
    ),
)
def test_removed_symbols_are_not_public(name: str) -> None:
    assert not hasattr(fastapi_canon.websockets, name)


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


def test_public_signature_types_are_exported() -> None:
    for name in (
        "WebSocket",
        "WebSocketNamespace",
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
        "RpcResponseMessage",
        "RpcProtocol",
    ):
        assert name in fastapi_canon.websockets.__all__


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
