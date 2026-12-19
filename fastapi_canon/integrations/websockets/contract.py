from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Self

from fastapi_canon.error import AnyError, ErrorCatalog, registry_scope
from fastapi_canon.integrations.websockets.documents import (
    BinaryStreamDocument,
    CloseDocument,
    ConnectionDetails,
    HandshakeError,
    ServerDocument,
    SocketDetails,
    SocketDocument,
    SocketProtocolDocument,
    StreamContentTypes,
    TransportDocument,
)
from fastapi_canon.integrations.websockets.errors import (
    ProtocolDefinitionError,
    RpcErrorBinding,
)
from fastapi_canon.integrations.websockets.protocol import (
    ChannelPathParams,
    RpcProtocol,
)
from fastapi_canon.integrations.websockets.sockets import RpcSocketProtocol
from fastapi_canon.integrations.websockets.streams import RpcStreamDirection
from fastapi_canon.integrations.websockets.websocket import (
    REJECTION_CLOSE_CODES,
    close_reason,
)

if TYPE_CHECKING:
    from fastapi_canon.integrations.websockets.definition import (
        RpcAnyEndpoint,
        RpcDefinition,
        RpcEndpoint,
        RpcSocketEndpoint,
        RpcStreamEndpoint,
    )


ServerVariableName = str


@dataclass(frozen=True, slots=True)
class ServerVariable:
    default: str
    description: str | None = None
    enum: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.default, str):
            raise ProtocolDefinitionError(
                "OpenRPC server variable defaults must be strings"
            )
        if any(not isinstance(value, str) for value in self.enum):
            raise ProtocolDefinitionError(
                "OpenRPC server variable enums must be strings"
            )
        if self.enum and self.default not in self.enum:
            raise ProtocolDefinitionError(
                "OpenRPC server variable default must be one of its enum values"
            )

    # smelt: ignore-next[typing/untyped-dict-return] -- public OpenRPC object
    def document(self) -> dict[str, Any]:
        value: dict[str, Any] = {"default": self.default}
        if self.description is not None:
            value["description"] = self.description
        if self.enum:
            value["enum"] = list(self.enum)
        return value


@dataclass(frozen=True, slots=True)
class RpcContract:
    protocol: RpcProtocol
    title: str
    description: str = "Typed JSON-RPC API."
    # smelt: ignore-next[typing/untyped-dict-field] -- public, callers may add keys
    servers: tuple[Mapping[str, Any], ...] = ()
    # smelt: ignore-next[typing/untyped-dict-field] -- public, callers may add keys
    binary_streams: tuple[Mapping[str, Any], ...] = ()
    # smelt: ignore-next[typing/untyped-dict-field] -- public, callers may add keys
    sockets: tuple[Mapping[str, Any], ...] = ()
    _error_registry: ErrorCatalog | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if not self.title:
            raise ProtocolDefinitionError("RPC contract title cannot be empty")
        for name in ("servers", "binary_streams", "sockets"):
            object.__setattr__(
                self,
                name,
                tuple(
                    MappingProxyType(deepcopy(dict(item)))
                    for item in getattr(self, name)
                ),
            )

    def with_error_catalog(self, catalog: ErrorCatalog | None) -> Self:
        return replace(self, _error_registry=catalog)

    # smelt: ignore-next[typing/untyped-dict-return] -- public OpenRPC document
    def to_openrpc(self) -> dict[str, Any]:
        from fastapi_canon.integrations.websockets.schema import render_openrpc

        with registry_scope(self._error_registry):
            return render_openrpc(
                self.protocol,
                title=self.title,
                description=self.description,
                servers=self.servers,
                binary_streams=self.binary_streams,
                sockets=self.sockets,
            )

    def to_json(self) -> str:
        return json.dumps(self.to_openrpc(), indent=2, ensure_ascii=False) + "\n"

    def write(self, path: str | Path) -> None:
        target = Path(path)
        target.write_text(self.to_json(), encoding="utf-8", newline="\n")


def contract_from_service(
    service: RpcDefinition,
    *,
    title: str,
    base_url: str,
    description: str,
    variables: Mapping[ServerVariableName, ServerVariable] | None,
) -> RpcContract:
    return contract_from_endpoints(
        service.endpoints,
        service.freeze(),
        title=title,
        base_url=base_url,
        description=description,
        variables=variables,
    )


def contract_from_endpoints(
    endpoints: Sequence[RpcAnyEndpoint],
    protocol: RpcProtocol,
    *,
    title: str,
    base_url: str,
    description: str,
    handshakes: Mapping[str, tuple[AnyError, ...]] | None = None,
    variables: Mapping[ServerVariableName, ServerVariable] | None = None,
) -> RpcContract:
    from fastapi_canon.integrations.websockets.definition import (
        RpcEndpoint,
        RpcSocketEndpoint,
        RpcStreamEndpoint,
    )

    if (
        not isinstance(base_url, str)
        or not base_url
        or not (base_url.startswith(("http://", "https://", "ws://", "wss://", "{")))
    ):
        raise ProtocolDefinitionError(
            "RPC contract base_url must be an HTTP or WebSocket URL"
        )
    if base_url.startswith("https://"):
        base_url = "wss://" + base_url.removeprefix("https://")
    elif base_url.startswith("http://"):
        base_url = "ws://" + base_url.removeprefix("http://")
    base_url = base_url.rstrip("/")
    supplied = dict(variables if variables is not None else {})
    used: set[str] = set()
    servers: list[ServerDocument] = []
    streams: list[BinaryStreamDocument] = []
    sockets: list[SocketDocument] = []
    for endpoint in endpoints:
        match endpoint:
            case RpcEndpoint():
                path_model = endpoint.path_model
            case RpcStreamEndpoint():
                path_model = endpoint.stream.path_model
            case RpcSocketEndpoint():
                path_model = endpoint.socket.path_model
        if path_model is not None and issubclass(path_model, ChannelPathParams):
            missing = path_model.missing_path_inputs(
                re.findall(r"{([^{}]+)}", endpoint.path)
            )
            if missing:
                fields = ", ".join(repr(name) for name in sorted(missing))
                raise ProtocolDefinitionError(
                    f"RPC path parameters {fields} are not variables of "
                    f"{endpoint.path!r}"
                )
        url = base_url + endpoint.path
        names = tuple(dict.fromkeys(re.findall(r"{([^{}]+)}", url)))
        used.update(names)
        documented = {
            name: supplied.get(name, ServerVariable(default=f"{{{name}}}")).document()
            for name in names
        }
        document: ServerDocument | BinaryStreamDocument | SocketDocument
        match endpoint:
            case RpcEndpoint():
                document = _server(endpoint, url, documented)
                servers.append(document)
            case RpcStreamEndpoint():
                document = _binary_stream(endpoint, url, documented)
                streams.append(document)
            case RpcSocketEndpoint():
                document = _socket(endpoint, url, documented)
                sockets.append(document)
        if handshakes is not None and endpoint.path in handshakes:
            document["x-canon-handshake-errors"] = [
                HandshakeError(status=error.status, code=error.code, title=error.title)
                for error in handshakes[endpoint.path]
            ]
    unused = set(supplied) - used
    if unused:
        raise ProtocolDefinitionError(
            "RPC contract variables are not present in any endpoint URL: "
            + ", ".join(sorted(unused))
        )
    return RpcContract(
        protocol,
        title,
        description,
        tuple(servers),
        tuple(streams),
        tuple(sockets),
    )


def _server(
    endpoint: RpcEndpoint[Any], url: str, variables: dict[str, dict[str, Any]]
) -> ServerDocument:
    transport: TransportDocument = {
        "type": "websocket",
        "messageEncoding": "json",
        "frameType": "text",
    }
    if endpoint.subprotocol:
        transport["subprotocols"] = [endpoint.subprotocol]
    document: ServerDocument = {
        "name": endpoint.name,
        "url": url,
        "x-rpckit-transport": transport,
    }
    if endpoint.summary:
        document["summary"] = endpoint.summary
    if variables:
        document["variables"] = variables
    return document


def _binary_stream(
    endpoint: RpcStreamEndpoint[Any], url: str, variables: dict[str, dict[str, Any]]
) -> BinaryStreamDocument:
    stream = endpoint.stream
    content_types: StreamContentTypes = {}
    if stream.direction is not RpcStreamDirection.CLIENT_TO_SERVER:
        content_types["contentType"] = stream.content_type
    if stream.input_content_type is not None:
        content_types["inputContentType"] = stream.input_content_type
    summary = stream.summary or endpoint.summary
    return {
        "name": stream.name,
        "url": url,
        "direction": stream.direction.value,
        **content_types,
        "frameType": "binary",
        **_connection_details(summary, variables, endpoint.subprotocol),
    }


def _socket(
    endpoint: RpcSocketEndpoint[Any], url: str, variables: dict[str, dict[str, Any]]
) -> SocketDocument:
    definition = endpoint.socket
    details: SocketDetails = {}
    if definition.closes:
        details["closes"] = [_close(binding) for binding in definition.closes]
    if definition.protocol is not None:
        details["x-rpckit-protocol"] = _socket_protocol(definition.protocol)
    summary = definition.summary or endpoint.summary
    return {
        "name": definition.name,
        "url": url,
        "messageTypes": [item.value for item in definition.messages],
        **_connection_details(summary, variables, endpoint.subprotocol),
        **details,
    }


def _connection_details(
    summary: str | None, variables: dict[str, dict[str, Any]], subprotocol: str | None
) -> ConnectionDetails:
    details: ConnectionDetails = {}
    if summary:
        details["summary"] = summary
    if variables:
        details["variables"] = variables
    if subprotocol:
        details["subprotocols"] = [subprotocol]
    return details


def _close(binding: RpcErrorBinding[Any]) -> CloseDocument:
    assert binding.rejection is not None
    document: CloseDocument = {
        "code": REJECTION_CLOSE_CODES[binding.rejection],
        "x-rpckit-code": binding.code,
    }
    if (reason := binding.static_message) is not None:
        document["reason"] = close_reason(reason)
    return document


def _socket_protocol(protocol: RpcSocketProtocol) -> SocketProtocolDocument:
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
