from typing import NamedTuple, NotRequired, TypedDict

from pydantic import JsonValue

type JsonObject = dict[str, JsonValue]

SchemaReference = TypedDict("SchemaReference", {"$ref": str})


class InputKey(NamedTuple):
    url: str
    name: str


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


ConnectionDocument = TypedDict(
    "ConnectionDocument",
    {
        "name": str,
        "url": str,
        "x-canon-transport": TransportDocument,
        "x-canon-handshake-errors": NotRequired[list[HandshakeError]],
        "summary": NotRequired[str],
        "variables": NotRequired[dict[str, JsonObject]],
    },
)


class StreamMediaTypes(TypedDict, total=False):
    mediaType: str | None
    inputMediaType: str


# smelt: ignore[pydantic/prefer-model] -- part of the TypedDict contract document
class QueryDocument(TypedDict):
    schema: JsonObject
    required: bool


class ConnectionDetails(HandshakeDetails, total=False):
    summary: str
    variables: dict[str, JsonObject]
    query: dict[str, QueryDocument]
    subprotocols: list[str]


class CloseDocument(TypedDict):
    code: int
    reason: str


class CloseDetails(TypedDict, total=False):
    closes: list[CloseDocument]


class BinaryStreamDocument(StreamMediaTypes, ConnectionDetails, CloseDetails):
    name: str
    url: str
    direction: str
    frameType: str


class SocketProtocolDocument(TypedDict):
    name: str
    version: NotRequired[str]
    encoding: str
    schemas: NotRequired[list[str]]


SocketDetails = TypedDict(
    "SocketDetails",
    {"x-canon-protocol": SocketProtocolDocument},
    total=False,
)


class SocketDocument(ConnectionDetails, CloseDetails, SocketDetails):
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
        "x-canon-code": str,
        "x-canon-problem-schema": SchemaReference,
        "x-canon-problem-type": str | None,
    },
)

MethodOptions = TypedDict(
    "MethodOptions",
    {
        "x-canon-params-optional": bool,
        "x-canon-idempotent": bool,
        "x-canon-request-timeout": float | None,
        "x-canon-session": str,
        "summary": str,
    },
    total=False,
)

MethodReferences = TypedDict(
    "MethodReferences",
    {
        "x-canon-params-schema": SchemaReference,
        "errors": list[ErrorDocument],
        "servers": list[JsonObject],
    },
    total=False,
)

_MethodRequest = TypedDict(
    "_MethodRequest", {"x-canon-request-schema": SchemaReference}
)


class MethodDocument(MethodOptions, MethodReferences, _MethodRequest):
    name: str
    paramStructure: str
    params: list[ContentDocument]
    result: ContentDocument


SubscriptionOptions = TypedDict(
    "SubscriptionOptions",
    {"x-canon-params-optional": bool, "x-canon-session": str},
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
