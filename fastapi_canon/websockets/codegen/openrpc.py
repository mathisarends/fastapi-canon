from __future__ import annotations

from collections.abc import Iterable, Mapping
from itertools import chain
from typing import Any, NotRequired

from fastapi_canon.websockets.documents import MethodDocument
from fastapi_canon.websockets.request_metadata import (
    REQUEST_METADATA_CAPABILITY,
)

from .declarations import (
    discriminator_declarations,
    reachable_declarations,
    schema_declarations,
)
from .endpoints import (
    connection_reference,
    parse_binary_streams,
    parse_connections,
    parse_sockets,
    validate_connection_references,
)
from .ir import (
    ApiNode,
    BinaryStreamDecl,
    ClientIr,
    ErrorDecl,
    NotificationDecl,
    ParamDecl,
    Primitive,
    PrimitiveType,
    RouteDecl,
    SocketDecl,
    UnsupportedSchemaError,
    additional_properties,
    member_name,
    named_types,
    ref_name,
    type_expression,
)

_LEGACY_PREFIXES = ("x-rpckit-", "x-rpc-")
_LEGACY_NAMES = {
    "raw-sockets": "sockets",
    "details-schema": "problem-schema",
    "subscriptions": "streams",
}
_EXTENSION_CONTAINERS = frozenset(
    {
        "methods",
        "servers",
        "errors",
        "error",
        "closes",
        "x-canon-binary-streams",
        "x-canon-sockets",
        "x-canon-streams",
        "x-canon-notifications",
        "x-canon-request-cancellation",
    }
)


def build_ir(document: dict[str, Any]) -> ClientIr:
    if "x-rpc-client-methods" in document:
        raise UnsupportedSchemaError(
            "x-rpc-client-methods is no longer supported: every method is "
            "implemented by the server"
        )
    _reject_legacy_extensions(document)
    schemas: dict[str, Any] = document.get("components", {}).get("schemas", {})
    for schema in schemas.values():
        _reject_legacy_extensions(schema)
        if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
            _reject_legacy_extensions(schema["properties"].get("meta"))
    methods: list[_MethodInput] = document.get("methods", [])
    discriminator_enums, discriminator_fields = discriminator_declarations(schemas)
    info = document.get("info", {})
    routes = tuple(_route(method, schemas) for method in methods)
    root_operations = tuple(route for route in routes if not route.path)
    connections = parse_connections(document)
    connection_variables = {
        variable.name
        for variable in chain.from_iterable(
            connection.variables for connection in connections
        )
    }
    binary_streams = parse_binary_streams(document, connection_variables)
    sockets = parse_sockets(document, connection_variables)
    duplicates = sorted(
        {stream.name for stream in binary_streams} & {socket.name for socket in sockets}
    )
    if duplicates:
        raise UnsupportedSchemaError(
            "Names are both a binary stream and a socket: " + ", ".join(duplicates)
        )
    api = _api_tree(
        (route for route in routes if route.path),
        (stream for stream in binary_streams if stream.path),
        (socket for socket in sockets if socket.path),
    )
    notifications = _notifications(document, schemas)
    validate_connection_references(routes, notifications, connections)
    declarations = (
        *discriminator_enums,
        *schema_declarations(schemas, discriminator_fields),
    )
    socket_messages = [
        message
        for message in chain.from_iterable(
            (socket.client_message, socket.server_message) for socket in sockets
        )
        if message is not None
    ]
    return ClientIr(
        title=info.get("title", "WebSocket"),
        version=str(info.get("version", "0.0.0")),
        protocol_version=document.get("x-canon-protocol-version"),
        heartbeat=document.get("x-canon-heartbeat")
        == {"method": "$/ping", "params": {}, "result": None},
        request_metadata=document.get("x-canon-request-metadata")
        == REQUEST_METADATA_CAPABILITY
        and type(document["x-canon-request-metadata"].get("version")) is int
        and type(document["x-canon-request-metadata"].get("maxBytes")) is int,
        connections=connections,
        declarations=reachable_declarations(
            declarations,
            _roots(routes, notifications)
            | set(chain.from_iterable(map(named_types, socket_messages))),
        ),
        root_operations=root_operations,
        api=api,
        notifications=notifications,
        binary_streams=binary_streams,
        sockets=sockets,
    )


def _reject_legacy_extensions(value: object) -> None:
    match value:
        case list() | tuple():
            for entry in value:
                _reject_legacy_extensions(entry)
        case dict():
            for key, entry in value.items():
                if key.startswith(_LEGACY_PREFIXES):
                    suffix = key.split("-", 2)[2]
                    replacement = _LEGACY_NAMES.get(suffix, suffix)
                    raise UnsupportedSchemaError(
                        f"{key} was renamed to x-canon-{replacement}. "
                        "Re-export the OpenRPC contract and regenerate clients."
                    )
                if key in _EXTENSION_CONTAINERS:
                    _reject_legacy_extensions(entry)


class _MethodInput(MethodDocument):
    description: NotRequired[str]
    tags: NotRequired[list[dict[str, str]]]
    deprecated: NotRequired[bool]


def _route(method: _MethodInput, schemas: dict[str, Any]) -> RouteDecl:
    if "x-canon-request-schema" not in method:
        raise UnsupportedSchemaError(
            f"Method {method['name']} carries no x-canon-request-schema; "
            "the document was not rendered by fastapi_canon.websockets"
        )
    *path, operation_name = method["name"].split(".")
    params_schema = method.get("x-canon-params-schema")
    return RouteDecl(
        wire_name=method["name"],
        operation_name=operation_name,
        path=tuple(path),
        method_member=member_name(method["name"]),
        params=tuple(_parameter(parameter) for parameter in method.get("params", ())),
        params_model=None if params_schema is None else ref_name(params_schema),
        accepts_extra_params=(
            params_schema is not None
            and additional_properties(schemas.get(ref_name(params_schema), {}))
            is not None
        ),
        result=type_expression(method["result"]["schema"]),
        summary=method.get("summary", ""),
        description=method.get("description", ""),
        tags=tuple(tag["name"] for tag in method.get("tags", ())),
        errors=tuple(_error(error) for error in method.get("errors", ())),
        connection=connection_reference(method, owner=f"Method {method['name']!r}"),
        deprecated=bool(method.get("deprecated", False)),
        params_optional=method.get("x-canon-params-optional") is True,
        idempotent=method.get("x-canon-idempotent") is True,
        session=_session(method, owner=f"Method {method['name']!r}"),
    )


def _parameter(parameter: Mapping[str, Any]) -> ParamDecl:
    schema = parameter["schema"]
    return ParamDecl(
        parameter["name"],
        type_expression(schema),
        required=bool(parameter.get("required")),
        default=schema.get("default"),
        has_default="default" in schema,
    )


def _error(error: Mapping[str, Any]) -> ErrorDecl:
    code = error.get("x-canon-code")
    if not isinstance(code, str) or not code:
        raise UnsupportedSchemaError("OpenRPC errors need a non-empty x-canon-code")
    problem_schema = error.get("x-canon-problem-schema")
    problem_type = error.get("x-canon-problem-type")
    if problem_schema is None or not isinstance(problem_type, str):
        raise UnsupportedSchemaError(
            f"OpenRPC error {code!r} carries no problem. Re-export the contract."
        )
    return ErrorDecl(
        numeric_code=error["code"],
        code=code,
        message=error["message"],
        details=type_expression(problem_schema),
        problem_type=problem_type,
    )


def _notifications(
    document: dict[str, Any], schemas: dict[str, Any]
) -> tuple[NotificationDecl, ...]:
    declarations: list[NotificationDecl] = []
    for notification in document.get("x-canon-notifications", ()):
        *path, operation_name = notification["name"].split(".")
        summary = notification.get("summary", "")
        overflow = notification.get("x-canon-event-overflow")
        if overflow == "latest":
            summary = f"{summary} Only the latest pending update is retained.".strip()
        elif overflow == "drop_oldest":
            summary = f"{summary} Older pending updates may be dropped.".strip()
        declarations.append(
            NotificationDecl(
                wire_name=notification["name"],
                operation_name=operation_name,
                path=tuple(path),
                payload=type_expression(notification["payload"]),
                message=type_expression(notification["message"]),
                summary=summary,
                errors=tuple(_error(error) for error in notification.get("errors", ())),
                connection=connection_reference(
                    notification,
                    owner=f"Notification {notification['name']!r}",
                ),
                session=_session(
                    notification, owner=f"Notification {notification['name']!r}"
                ),
            )
        )
    for subscription in document.get("x-canon-streams", ()):
        *path, operation_name = subscription["name"].split(".")
        params_schema = subscription.get("params")
        params_model = None if params_schema is None else ref_name(params_schema)
        properties = (
            {} if params_model is None else schemas[params_model].get("properties", {})
        )
        required = (
            set()
            if params_model is None
            else set(schemas[params_model].get("required", ()))
        )
        declarations.append(
            NotificationDecl(
                wire_name=subscription["name"],
                operation_name=operation_name,
                path=tuple(path),
                payload=type_expression(subscription["payload"]),
                message=PrimitiveType(Primitive.ANY),
                summary=subscription.get("summary", ""),
                connection=connection_reference(
                    subscription,
                    owner=f"Message stream {subscription['name']!r}",
                ),
                subscription=True,
                session=_session(
                    subscription, owner=f"Message stream {subscription['name']!r}"
                ),
                params_optional=subscription.get("x-canon-params-optional") is True,
                errors=tuple(_error(error) for error in subscription.get("errors", ())),
                params_model=params_model,
                accepts_extra_params=(
                    params_model is not None
                    and additional_properties(schemas[params_model]) is not None
                ),
                params=tuple(
                    _parameter(
                        {"name": name, "schema": schema, "required": name in required}
                    )
                    for name, schema in properties.items()
                ),
            )
        )
    return tuple(declarations)


def _session(operation: Mapping[str, Any], *, owner: str) -> str | None:
    session = operation.get("x-canon-session")
    if session is not None and (
        not isinstance(session, str) or not operation["name"].startswith(session + ".")
    ):
        raise UnsupportedSchemaError(
            f"{owner} needs an x-canon-session naming one of its namespaces"
        )
    return session


def _roots(
    operations: tuple[RouteDecl, ...],
    notifications: tuple[NotificationDecl, ...],
) -> set[str]:
    roots = {
        operation.params_model
        for operation in operations
        if operation.params_model is not None
    }
    for operation in operations:
        roots.update(named_types(operation.result))
        for parameter in operation.params:
            roots.update(named_types(parameter.type))
        for error in operation.errors:
            roots.update(named_types(error.data))
    for notification in notifications:
        for error in notification.errors:
            roots.update(named_types(error.details))
        roots.update(named_types(notification.payload))
        roots.update(named_types(notification.message))
        if notification.params_model is not None:
            roots.add(notification.params_model)
        for parameter in notification.params:
            roots.update(named_types(parameter.type))
    return roots


def _api_tree(
    routes: Iterable[RouteDecl],
    streams: Iterable[BinaryStreamDecl] = (),
    sockets: Iterable[SocketDecl] = (),
) -> tuple[ApiNode, ...]:
    root = _ApiBranch()
    for route in routes:
        root.branch(route.path).operations.append(route)
    for stream in streams:
        root.branch(stream.path).streams.append(stream)
    for socket in sockets:
        root.branch(socket.path).sockets.append(socket)
    return root.children(())


class _ApiBranch:
    def __init__(self) -> None:
        self.operations: list[RouteDecl] = []
        self.streams: list[BinaryStreamDecl] = []
        self.sockets: list[SocketDecl] = []
        self._branches: dict[str, _ApiBranch] = {}

    def branch(self, path: tuple[str, ...]) -> _ApiBranch:
        current = self
        for segment in path:
            if segment not in current._branches:
                current._branches[segment] = _ApiBranch()
            current = current._branches[segment]
        return current

    def children(self, parent: tuple[str, ...]) -> tuple[ApiNode, ...]:
        return tuple(
            ApiNode(
                segment=segment,
                path=(*parent, segment),
                operations=tuple(child.operations),
                streams=tuple(child.streams),
                sockets=tuple(child.sockets),
                children=child.children((*parent, segment)),
            )
            for segment, child in self._branches.items()
        )
