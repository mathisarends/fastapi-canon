from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from itertools import chain
from typing import Any
from urllib.parse import urlsplit

from .ir import (
    BinaryStreamDecl,
    ConnectionDecl,
    ConnectionVariableDecl,
    MessageStreamDecl,
    ParamDecl,
    Primitive,
    PrimitiveType,
    RouteDecl,
    SocketDecl,
    SocketProtocolDecl,
    TransportDecl,
    TypeExpr,
    UnionType,
    UnsupportedSchemaError,
    ref_name,
    type_expression,
)

_STREAM_DIRECTIONS = ("server-to-client", "client-to-server", "bidirectional")
_RENAMED_MEDIA_TYPES = (
    ("contentType", "mediaType"),
    ("inputContentType", "inputMediaType"),
)
_PROTOCOL_TOKEN = re.compile(r"[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*")
_MESSAGE_TYPES = ("text", "binary")


def parse_connections(document: dict[str, Any]) -> tuple[ConnectionDecl, ...]:
    connections: list[ConnectionDecl] = []
    for connection in document.get("servers", ()):
        name, url = connection["name"], connection["url"]
        variables = _url_variables(connection, f"Connection {name!r}")
        connections.append(
            ConnectionDecl(
                name=name,
                url=url,
                summary=connection.get("summary", ""),
                description=connection.get("description", ""),
                variables=variables,
                transport=_transport(connection.get("x-canon-transport"), name),
                call_variables=tuple(
                    variable
                    for variable in _call_variables(url, variables)
                    if variable.required
                ),
            )
        )
    return tuple(connections)


def connection_sessions(
    operations: Iterable[RouteDecl | MessageStreamDecl],
    connections: tuple[ConnectionDecl, ...],
) -> dict[str, str]:
    variables = {
        connection.name: ", ".join(item.name for item in connection.call_variables)
        for connection in connections
        if connection.call_variables
    }
    dedicated = [
        item
        for item in operations
        if item.session is None and item.connection in variables
    ]
    for item in dedicated:
        if not item.path:
            raise UnsupportedSchemaError(
                f"Operation {item.wire_name!r} needs a namespace to connect with "
                f"{variables[str(item.connection)]}. Set namespace= on its router."
            )
    return {
        item.wire_name: min(
            (
                ".".join(other.path)
                for other in dedicated
                if other.connection == item.connection
                and item.path[: len(other.path)] == other.path
            ),
            key=len,
        )
        for item in dedicated
    }


def parse_binary_streams(  # noqa: C901, PLR0912 -- checks each contract field in order
    document: dict[str, Any],
) -> tuple[BinaryStreamDecl, ...]:
    values = document.get("x-canon-binary-streams", ())
    if not isinstance(values, list | tuple):
        raise UnsupportedSchemaError("x-canon-binary-streams must be an array")
    streams: list[BinaryStreamDecl] = []
    names: set[str] = set()
    for value in values:
        if not isinstance(value, dict):
            raise UnsupportedSchemaError("Binary stream entries must be objects")
        name = value.get("name")
        url = value.get("url")
        direction = value.get("direction")
        media_type = value.get("mediaType")
        input_media_type = value.get("inputMediaType")
        if not isinstance(name, str) or not name:
            raise UnsupportedSchemaError("Binary streams need a non-empty name")
        if name in names:
            raise UnsupportedSchemaError(f"Duplicate binary stream name: {name}")
        names.add(name)
        for previous, current in _RENAMED_MEDIA_TYPES:
            if previous in value:
                raise UnsupportedSchemaError(
                    f"Binary stream {name!r} uses {previous}, which is now {current}; "
                    "export the contract again"
                )
        if not isinstance(url, str) or not url:
            raise UnsupportedSchemaError(
                f"Binary stream {name!r} needs a non-empty URL"
            )
        if direction not in _STREAM_DIRECTIONS:
            raise UnsupportedSchemaError(
                f"Binary stream {name!r} has unsupported direction {direction!r}; "
                "expected one of " + ", ".join(_STREAM_DIRECTIONS)
            )
        if direction == "client-to-server":
            if media_type is not None:
                raise UnsupportedSchemaError(
                    f"Binary stream {name!r} is client-to-server and cannot "
                    "declare an output mediaType"
                )
        else:
            media_type = media_type or "application/octet-stream"
            if not isinstance(media_type, str):
                raise UnsupportedSchemaError(
                    f"Binary stream {name!r} needs a non-empty mediaType"
                )
        if direction == "server-to-client":
            if input_media_type is not None:
                raise UnsupportedSchemaError(
                    f"Binary stream {name!r} is server-to-client and cannot "
                    "declare an inputMediaType"
                )
        elif not isinstance(input_media_type, str) or not input_media_type:
            raise UnsupportedSchemaError(
                f"Binary stream {name!r} needs a non-empty inputMediaType"
            )
        if value.get("frameType", "binary") != "binary":
            raise UnsupportedSchemaError(
                f"Binary stream {name!r} must use binary frames"
            )
        subprotocols = _subprotocols(value, f"Binary stream {name!r}")
        declared = _url_variables(value, f"Binary stream {name!r}")
        *path, operation_name = name.split(".")
        streams.append(
            BinaryStreamDecl(
                wire_name=name,
                operation_name=operation_name,
                path=tuple(path),
                url=url,
                media_type=media_type,
                summary=value.get("summary", ""),
                description=value.get("description", ""),
                tags=tuple(tag["name"] for tag in value.get("tags", ())),
                variables=declared,
                subprotocols=tuple(subprotocols),
                direction=direction,
                input_media_type=input_media_type,
                call_variables=_call_variables(url, declared),
                query=_query(value, f"Binary stream {name!r}", declared),
            )
        )
    return tuple(streams)


def parse_sockets(document: dict[str, Any]) -> tuple[SocketDecl, ...]:
    values = document.get("x-canon-sockets", ())
    if not isinstance(values, list | tuple):
        raise UnsupportedSchemaError("x-canon-sockets must be an array")
    sockets: list[SocketDecl] = []
    names: set[str] = set()
    for value in values:
        if not isinstance(value, dict):
            raise UnsupportedSchemaError("Socket entries must be objects")
        name = value.get("name")
        url = value.get("url")
        if not isinstance(name, str) or not name:
            raise UnsupportedSchemaError("Sockets need a non-empty name")
        if name in names:
            raise UnsupportedSchemaError(f"Duplicate socket name: {name}")
        names.add(name)
        if not isinstance(url, str) or not url:
            raise UnsupportedSchemaError(f"Socket {name!r} needs a non-empty URL")
        message_types = value.get("messageTypes", list(_MESSAGE_TYPES))
        if not _distinct_message_types(message_types):
            raise UnsupportedSchemaError(
                f"Socket {name!r} messageTypes must list distinct values of "
                + ", ".join(_MESSAGE_TYPES)
            )
        declared = _url_variables(value, f"Socket {name!r}")
        messages = value.get("messages")
        if messages is not None and (
            tuple(message_types) != ("text",) or not _message_schemas(messages)
        ):
            raise UnsupportedSchemaError(
                f"Socket {name!r} messages require client/server JSON schemas "
                "and text frames"
            )
        client_message = (
            _socket_message_type(messages["client"], document) if messages else None
        )
        server_message = (
            _socket_message_type(messages["server"], document) if messages else None
        )
        *path, operation_name = name.split(".")
        sockets.append(
            SocketDecl(
                wire_name=name,
                operation_name=operation_name,
                path=tuple(path),
                url=url,
                message_types=tuple(message_types),
                summary=value.get("summary", ""),
                description=value.get("description", ""),
                variables=declared,
                subprotocols=_subprotocols(value, f"Socket {name!r}"),
                protocol=_socket_protocol(value, f"Socket {name!r}"),
                client_message=client_message,
                server_message=server_message,
                call_variables=_call_variables(url, declared),
                query=_query(value, f"Socket {name!r}", declared),
            )
        )
    return tuple(sockets)


def validate_connection_references(
    routes: tuple[RouteDecl, ...],
    message_streams: tuple[MessageStreamDecl, ...],
    connections: tuple[ConnectionDecl, ...],
) -> None:
    declared = {connection.name for connection in connections}
    missing = {
        item.connection
        for item in chain[RouteDecl | MessageStreamDecl](routes, message_streams)
        if item.connection is not None and item.connection not in declared
    }
    if missing:
        missing_names = ", ".join(sorted(missing))
        raise UnsupportedSchemaError(
            "Operations reference undeclared WebSocket connections: " + missing_names
        )


def connection_reference(document: Mapping[str, Any], *, owner: str) -> str | None:
    connections = document.get("servers", ())
    if len(connections) > 1:
        raise UnsupportedSchemaError(
            f"{owner} references multiple connections; "
            "a WebSocket operation uses one connection"
        )
    return connections[0]["name"] if connections else None


def _distinct_message_types(value: object) -> bool:
    if not isinstance(value, list | tuple) or not value:
        return False
    if any(item not in _MESSAGE_TYPES for item in value):
        return False
    return len(set(value)) == len(value)


def _message_schemas(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != {"client", "server"}:
        return False
    return all(isinstance(schema, dict) for schema in value.values())


def _transport(value: Any, connection_name: str) -> TransportDecl | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise UnsupportedSchemaError(
            f"Connection {connection_name!r} x-canon-transport must be an object"
        )
    transport_type = value.get("type")
    if not isinstance(transport_type, str) or not transport_type:
        raise UnsupportedSchemaError(
            f"Connection {connection_name!r} transport needs a non-empty type"
        )
    message_encoding = value.get("messageEncoding")
    if message_encoding is not None and not isinstance(message_encoding, str):
        raise UnsupportedSchemaError(
            f"Connection {connection_name!r} transport messageEncoding must be a string"
        )
    subprotocols = value.get("subprotocols", ())
    if not isinstance(subprotocols, list | tuple) or any(
        not isinstance(item, str) for item in subprotocols
    ):
        raise UnsupportedSchemaError(
            f"Connection {connection_name!r} transport subprotocols must be strings"
        )
    if transport_type == "websocket" and message_encoding != "json":
        raise UnsupportedSchemaError(
            f"Connection {connection_name!r} websocket transport must use JSON encoding"
        )
    known = {"type", "messageEncoding", "subprotocols"}
    return TransportDecl(
        type=transport_type,
        message_encoding=message_encoding,
        subprotocols=tuple(subprotocols),
        options=tuple(
            (name, item) for name, item in value.items() if name not in known
        ),
    )


def _socket_message_type(schema: dict[str, Any], document: dict[str, Any]) -> TypeExpr:
    seen = set()
    schemas = document.get("components", {}).get("schemas", {})
    while "$ref" in schema:
        name = ref_name(schema)
        if (
            not schema["$ref"].startswith("#/components/schemas/")
            or name not in schemas
        ):
            raise UnsupportedSchemaError(
                "Socket messages need local component references"
            )
        if name in seen:
            raise UnsupportedSchemaError("Cyclic socket message schema aliases")
        seen.add(name)
        target = schemas.get(name, {})
        if set(target) != {"$ref"}:
            break
        schema = target
    return type_expression(schema)


def _socket_protocol(value: dict[str, Any], owner: str) -> SocketProtocolDecl | None:
    protocol = value.get("x-canon-protocol")
    if protocol is None:
        return None
    if not isinstance(protocol, dict):
        raise UnsupportedSchemaError(f"{owner} x-canon-protocol must be an object")
    name = protocol.get("name")
    encoding = protocol.get("encoding", "json")
    version = protocol.get("version")
    schemas = protocol.get("schemas", [])
    if not isinstance(name, str) or not _PROTOCOL_TOKEN.fullmatch(name):
        raise UnsupportedSchemaError(f"{owner} protocol name must be a lowercase token")
    if not isinstance(encoding, str) or not _PROTOCOL_TOKEN.fullmatch(encoding):
        raise UnsupportedSchemaError(
            f"{owner} protocol encoding must be a lowercase token"
        )
    if version is not None and (not isinstance(version, str) or not version):
        raise UnsupportedSchemaError(
            f"{owner} protocol version must be a non-empty string"
        )
    if not isinstance(schemas, list) or any(
        not isinstance(item, str) or not item or item.split() != [item]
        for item in schemas
    ):
        raise UnsupportedSchemaError(f"{owner} protocol schemas must be URI references")
    return SocketProtocolDecl(
        name=name, encoding=encoding, version=version, schemas=tuple(schemas)
    )


def _subprotocols(value: dict[str, Any], owner: str) -> tuple[str, ...]:
    subprotocols = value.get("subprotocols", ())
    if not isinstance(subprotocols, list | tuple) or any(
        not isinstance(item, str) or not item for item in subprotocols
    ):
        raise UnsupportedSchemaError(f"{owner} subprotocols must be strings")
    return tuple(subprotocols)


def _call_variables(
    url: str, variables: tuple[ConnectionVariableDecl, ...]
) -> tuple[ConnectionVariableDecl, ...]:
    authority = urlsplit(url).netloc or url.partition("/")[0]
    return tuple(
        variable for variable in variables if f"{{{variable.name}}}" not in authority
    )


def _query(
    value: dict[str, Any], owner: str, variables: tuple[ConnectionVariableDecl, ...]
) -> tuple[ParamDecl, ...]:
    query = value.get("query", {})
    if not isinstance(query, dict) or any(
        not isinstance(item, dict) or not isinstance(item.get("schema"), dict)
        for item in query.values()
    ):
        raise UnsupportedSchemaError(f"{owner} query inputs need a schema")
    repeated = sorted({variable.name for variable in variables} & set(query))
    if repeated:
        raise UnsupportedSchemaError(
            f"{owner} query input {repeated[0]!r} is also a URL variable"
        )
    return tuple(
        ParamDecl(
            name=name,
            type=_sendable(type_expression(item["schema"])),
            required=item.get("required") is True,
        )
        for name, item in query.items()
    )


def _variable_type(variable: Mapping[str, Any]) -> TypeExpr:
    if enum := variable.get("enum"):
        return type_expression({"enum": enum})
    return _sendable(type_expression(variable.get("schema", {"type": "string"})))


def _sendable(expression: TypeExpr) -> TypeExpr:
    if not isinstance(expression, UnionType):
        return expression
    members = tuple(
        member
        for member in expression.members
        if member != PrimitiveType(Primitive.NULL)
    )
    return members[0] if len(members) == 1 else UnionType(members)


def _url_variables(
    value: dict[str, Any], owner: str
) -> tuple[ConnectionVariableDecl, ...]:
    variables = value.get("variables", {})
    if not isinstance(variables, dict):
        raise UnsupportedSchemaError(f"{owner} variables must be an object")
    return tuple(
        ConnectionVariableDecl(
            name=variable_name,
            default=variable["default"],
            description=variable.get("description", ""),
            enum=tuple(variable.get("enum", ())),
            type=_variable_type(variable),
        )
        for variable_name, variable in variables.items()
    )
