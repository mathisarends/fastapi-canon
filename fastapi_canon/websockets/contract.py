from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from fastapi_canon.error import AnyError, ErrorCatalog
from fastapi_canon.error.delivery import close_code

from .documents import (
    BinaryStreamDocument,
    CloseDetails,
    ConnectionDetails,
    ConnectionDocument,
    HandshakeError,
    InputKey,
    JsonObject,
    QueryDocument,
    SocketDetails,
    SocketDocument,
    SocketProtocolDocument,
    StreamMediaTypes,
    TransportDocument,
)
from .endpoints import (
    AnyEndpoint,
    MethodEndpoint,
    SocketEndpoint,
    StreamEndpoint,
)
from .errors import ProtocolDefinitionError
from .path_params import WebSocketPathParams, iter_input_types
from .protocol import ServiceProtocol
from .sockets import SocketProtocol
from .streams import StreamDirection


@dataclass(frozen=True, slots=True)
class WebSocketContract:
    protocol: ServiceProtocol
    title: str
    description: str = "Typed JSON-RPC API."
    # smelt: ignore-next[typing/untyped-dict-field] -- public, callers may add keys
    connections: tuple[Mapping[str, Any], ...] = ()
    # smelt: ignore-next[typing/untyped-dict-field] -- public, callers may add keys
    binary_streams: tuple[Mapping[str, Any], ...] = ()
    # smelt: ignore-next[typing/untyped-dict-field] -- public, callers may add keys
    sockets: tuple[Mapping[str, Any], ...] = ()
    registry: ErrorCatalog | None = field(default=None, repr=False, compare=False)
    input_types: Mapping[InputKey, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if not self.title:
            raise ProtocolDefinitionError("WebSocket contract title cannot be empty")
        self._freeze_documents()

    # smelt: ignore-next[typing/untyped-dict-return] -- public OpenRPC document
    def to_openrpc(self) -> dict[str, Any]:
        from .openrpc import render_openrpc  # noqa: PLC0415 -- load contract rendering only for an export

        return render_openrpc(
            self.protocol,
            title=self.title,
            description=self.description,
            connections=self.connections,
            binary_streams=self.binary_streams,
            sockets=self.sockets,
            registry=self.registry,
            input_types=self.input_types,
        )

    def _freeze_documents(self) -> None:
        for name in ("connections", "binary_streams", "sockets"):
            frozen = tuple(
                MappingProxyType(deepcopy(dict(item))) for item in getattr(self, name)
            )
            object.__setattr__(self, name, frozen)


def contract_from_endpoints(  # noqa: C901, PLR0912 -- adds each contract part in order
    endpoints: Sequence[AnyEndpoint],
    protocol: ServiceProtocol,
    *,
    title: str,
    base_url: str,
    description: str,
    handshakes: Mapping[str, tuple[AnyError, ...]] | None = None,
    query: Mapping[str, Mapping[str, QueryDocument]] = {},
    declared_types: Mapping[str, Mapping[str, Any]] = {},
    registry: ErrorCatalog | None = None,
) -> WebSocketContract:
    if (
        not isinstance(base_url, str)
        or not base_url
        or not (base_url.startswith(("http://", "https://", "ws://", "wss://", "{")))
    ):
        raise ProtocolDefinitionError(
            "WebSocket contract base_url must be an HTTP or WebSocket URL"
        )
    if base_url.startswith("https://"):
        base_url = "wss://" + base_url.removeprefix("https://")
    elif base_url.startswith("http://"):
        base_url = "ws://" + base_url.removeprefix("http://")
    base_url = base_url.rstrip("/")
    connections: list[ConnectionDocument] = []
    streams: list[BinaryStreamDocument] = []
    sockets: list[SocketDocument] = []
    input_types: dict[InputKey, Any] = {}
    for endpoint in endpoints:
        match endpoint:
            case MethodEndpoint():
                path_model = endpoint.path_model
            case StreamEndpoint():
                path_model = endpoint.stream.path_model
            case SocketEndpoint():
                path_model = endpoint.socket.path_model
        if path_model is not None and issubclass(path_model, WebSocketPathParams):
            missing = path_model.missing_path_inputs(
                re.findall(r"{([^{}]+)}", endpoint.path)
            )
            if missing:
                fields = ", ".join(repr(name) for name in sorted(missing))
                raise ProtocolDefinitionError(
                    f"WebSocket path parameters {fields} are not variables of "
                    f"{endpoint.path!r}"
                )
        url = base_url + endpoint.path
        names = tuple(dict.fromkeys(re.findall(r"{([^{}]+)}", url)))
        documented: dict[str, JsonObject] = {
            name: {"default": f"{{{name}}}"} for name in names
        }
        inputs = _query(endpoint.path, names, query.get(endpoint.path, {}))
        types = dict(declared_types.get(endpoint.path, {}))
        if path_model is not None:
            types.update(iter_input_types(path_model))
        for name in (*names, *inputs):
            input_types[InputKey(url, name)] = types.get(name, str)
        document: ConnectionDocument | BinaryStreamDocument | SocketDocument
        match endpoint:
            case MethodEndpoint():
                _reject_required(endpoint.path, inputs)
                document = _connection(endpoint, url, documented)
                connections.append(document)
            case StreamEndpoint():
                document = _binary_stream(endpoint, url, documented, query=inputs)
                streams.append(document)
            case SocketEndpoint():
                document = _socket(endpoint, url, documented, query=inputs)
                sockets.append(document)
        if handshakes is not None and endpoint.path in handshakes:
            document["x-canon-handshake-errors"] = [
                HandshakeError(status=error.status, code=error.code, title=error.title)
                for error in handshakes[endpoint.path]
            ]
    return WebSocketContract(
        protocol,
        title,
        description,
        tuple(connections),
        tuple(streams),
        tuple(sockets),
        registry,
        input_types,
    )


def _connection(
    endpoint: MethodEndpoint, url: str, variables: dict[str, JsonObject]
) -> ConnectionDocument:
    transport: TransportDocument = {
        "type": "websocket",
        "messageEncoding": "json",
        "frameType": "text",
    }
    if endpoint.subprotocol:
        transport["subprotocols"] = [endpoint.subprotocol]
    document: ConnectionDocument = {
        "name": endpoint.name,
        "url": url,
        "x-canon-transport": transport,
    }
    if endpoint.summary:
        document["summary"] = endpoint.summary
    if variables:
        document["variables"] = variables
    return document


def _query(
    path: str, variables: tuple[str, ...], inputs: Mapping[str, QueryDocument]
) -> dict[str, QueryDocument]:
    repeated = sorted(set(variables) & set(inputs))
    if repeated:
        raise ProtocolDefinitionError(
            f"Query input {repeated[0]!r} is also a URL variable of {path!r}"
        )
    return dict(inputs)


def _reject_required(path: str, inputs: Mapping[str, QueryDocument]) -> None:
    for name, item in inputs.items():
        if item["required"]:
            raise ProtocolDefinitionError(
                f"WebSocket {path!r} requires query input {name!r}, which generated "
                "clients cannot send. Give it a default, or set "
                "include_in_schema=False on Query() and add it when connecting."
            )


def _binary_stream(
    endpoint: StreamEndpoint,
    url: str,
    variables: dict[str, JsonObject],
    *,
    query: dict[str, QueryDocument],
) -> BinaryStreamDocument:
    stream = endpoint.stream
    media_types: StreamMediaTypes = {}
    if stream.direction is not StreamDirection.CLIENT_TO_SERVER:
        media_types["mediaType"] = stream.media_type
    if stream.input_media_type is not None:
        media_types["inputMediaType"] = stream.input_media_type
    summary = stream.summary or endpoint.summary
    return {
        "name": stream.name,
        "url": url,
        "direction": stream.direction.value,
        **media_types,
        "frameType": "binary",
        **_connection_details(summary, variables, endpoint.subprotocol, query=query),
        **_closes(endpoint.raises),
    }


def _socket(
    endpoint: SocketEndpoint,
    url: str,
    variables: dict[str, JsonObject],
    *,
    query: dict[str, QueryDocument],
) -> SocketDocument:
    definition = endpoint.socket
    details: SocketDetails = {}
    if definition.protocol is not None:
        details["x-canon-protocol"] = _socket_protocol(definition.protocol)
    summary = definition.summary or endpoint.summary
    return {
        "name": definition.name,
        "url": url,
        "messageTypes": [item.value for item in definition.messages],
        **_connection_details(summary, variables, endpoint.subprotocol, query=query),
        **_closes(endpoint.raises),
        **details,
    }


def _connection_details(
    summary: str | None,
    variables: dict[str, JsonObject],
    subprotocol: str | None,
    *,
    query: dict[str, QueryDocument],
) -> ConnectionDetails:
    details: ConnectionDetails = {}
    if summary:
        details["summary"] = summary
    if variables:
        details["variables"] = variables
    if query:
        details["query"] = query
    if subprotocol:
        details["subprotocols"] = [subprotocol]
    return details


def _closes(raises: Sequence[AnyError]) -> CloseDetails:
    if not raises:
        return {}
    return {
        "closes": [
            {"code": close_code(error.status), "reason": error.code} for error in raises
        ]
    }


def _socket_protocol(protocol: SocketProtocol) -> SocketProtocolDocument:
    document: SocketProtocolDocument
    if protocol.version is None:
        document = {"name": protocol.name, "encoding": protocol.encoding}
    else:
        document = {
            "name": protocol.name,
            "version": protocol.version,
            "encoding": protocol.encoding,
        }
    if protocol.schemas:
        document["schemas"] = list(protocol.schemas)
    return document
