from fastapi_canon._version import __version__

from .codec import RpcCodec
from .connection import (
    Connection,
    ConnectionExpiry,
    Disconnect,
    Handshake,
    Limits,
    RpcConnectionClose,
    RpcStateError,
    RpcWebSocket,
)
from .constants import LOGGER_NAME
from .contract import RpcContract, ServerVariable
from .drain import RpcDrain
from .endpoints import RpcEndpoint, RpcSocketEndpoint, RpcStreamEndpoint
from .envelopes import RpcFailure, RpcNotification, RpcRequestId, RpcSuccess
from .errors import (
    ProtocolDefinitionError,
)
from .middleware import (
    Middleware,
    RpcConnectionOutcome,
    RpcConnectionScope,
    RpcEndpointInfo,
    RpcMiddlewareLike,
    RpcRequestContext,
    RpcRequestOutcome,
    RpcRequestScope,
    RpcStreamEndpointInfo,
    RpcStreamOutcome,
    RpcStreamScope,
)
from .namespace import WebSocket, WebSocketNamespace
from .protocol import RpcProtocol
from .server import RpcResponseMessage, RpcServer
from .sockets import (
    MessageType,
    Socket,
    SocketMessage,
    SocketProtocol,
)
from .streams import (
    BinaryInput,
    BinaryOutput,
    RpcInputEnded,
    RpcInputEndMessage,
    RpcInputMessageType,
    RpcStreamClose,
    RpcStreamDirection,
)

__all__ = [
    "LOGGER_NAME",
    "BinaryInput",
    "BinaryOutput",
    "Connection",
    "ConnectionExpiry",
    "Disconnect",
    "Handshake",
    "Limits",
    "MessageType",
    "Middleware",
    "ProtocolDefinitionError",
    "RpcCodec",
    "RpcConnectionClose",
    "RpcConnectionOutcome",
    "RpcConnectionScope",
    "RpcContract",
    "RpcDrain",
    "RpcEndpoint",
    "RpcEndpointInfo",
    "RpcFailure",
    "RpcInputEndMessage",
    "RpcInputEnded",
    "RpcInputMessageType",
    "RpcMiddlewareLike",
    "RpcNotification",
    "RpcProtocol",
    "RpcRequestContext",
    "RpcRequestId",
    "RpcRequestOutcome",
    "RpcRequestScope",
    "RpcResponseMessage",
    "RpcServer",
    "RpcSocketEndpoint",
    "RpcStateError",
    "RpcStreamClose",
    "RpcStreamDirection",
    "RpcStreamEndpoint",
    "RpcStreamEndpointInfo",
    "RpcStreamOutcome",
    "RpcStreamScope",
    "RpcSuccess",
    "RpcWebSocket",
    "ServerVariable",
    "Socket",
    "SocketMessage",
    "SocketProtocol",
    "WebSocket",
    "WebSocketNamespace",
    "__version__",
]
