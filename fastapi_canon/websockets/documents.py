from typing import NotRequired, TypedDict

from pydantic import JsonValue

type JsonObject = dict[str, JsonValue]

SchemaReference = TypedDict("SchemaReference", {"$ref": str})


class TransportDocument(TypedDict):
    type: str
    messageEncoding: str
    frameType: str
    subprotocols: NotRequired[list[str]]


class HandshakeError(TypedDict):
    status: int
    code: str
    title: str


HandshakeDetails = TypedDict(
    "HandshakeDetails", {"x-canon-handshake-errors": list[HandshakeError]}, total=False
)


ServerDocument = TypedDict(
    "ServerDocument",
    {
        "name": str,
        "url": str,
        "x-rpckit-transport": TransportDocument,
        "x-canon-handshake-errors": NotRequired[list[HandshakeError]],
        "summary": NotRequired[str],
        "variables": NotRequired[dict[str, JsonObject]],
    },
)


class StreamContentTypes(TypedDict, total=False):
    contentType: str | None
    inputContentType: str


class ConnectionDetails(HandshakeDetails, total=False):
    summary: str
    variables: dict[str, JsonObject]
    subprotocols: list[str]


class BinaryStreamDocument(StreamContentTypes, ConnectionDetails):
    name: str
    url: str
    direction: str
    frameType: str


CloseDocument = TypedDict(
    "CloseDocument",
    {"code": int, "x-rpckit-code": str, "reason": NotRequired[str]},
)


class SocketProtocolDocument(TypedDict):
    name: str
    version: NotRequired[str]
    encoding: str
    schemas: NotRequired[list[str]]


SocketDetails = TypedDict(
    "SocketDetails",
    {"closes": list[CloseDocument], "x-rpckit-protocol": SocketProtocolDocument},
    total=False,
)


class SocketDocument(ConnectionDetails, SocketDetails):
    name: str
    url: str
    messageTypes: list[str]


class ContentDocument(TypedDict):
    name: str
    required: NotRequired[bool]
    schema: JsonObject


ErrorDocument = TypedDict(
    "ErrorDocument",
    {
        "code": int,
        "message": str,
        "x-rpckit-code": str,
        "x-canon-problem-schema": NotRequired[SchemaReference],
        "x-canon-problem-type": NotRequired[str | None],
        "x-rpckit-details-schema": NotRequired[JsonObject],
    },
)

MethodOptions = TypedDict(
    "MethodOptions",
    {
        "x-rpc-params-optional": bool,
        "x-rpc-idempotent": bool,
        "x-rpc-request-timeout": float | None,
        "x-rpc-session": str,
        "summary": str,
    },
    total=False,
)

MethodReferences = TypedDict(
    "MethodReferences",
    {
        "x-rpc-params-schema": SchemaReference,
        "errors": list[ErrorDocument],
        "servers": list[JsonObject],
    },
    total=False,
)

_MethodRequest = TypedDict("_MethodRequest", {"x-rpc-request-schema": SchemaReference})


class MethodDocument(MethodOptions, MethodReferences, _MethodRequest):
    name: str
    paramStructure: str
    params: list[ContentDocument]
    result: ContentDocument


SubscriptionOptions = TypedDict(
    "SubscriptionOptions",
    {"x-rpc-params-optional": bool, "x-rpc-session": str},
    total=False,
)


class SubscriptionReferences(TypedDict, total=False):
    errors: list[ErrorDocument]
    servers: list[JsonObject]
    summary: str


class SubscriptionDocument(SubscriptionOptions, SubscriptionReferences):
    name: str
    open: str
    cancel: str
    id: str
    direction: str
    encoding: str
    overflow: str
    reconnect: dict[str, str]
    params: SchemaReference | None
    payload: JsonObject
