from collections.abc import Iterable, Mapping
from copy import deepcopy
from itertools import chain
from typing import Any

from fastapi_canon.error import resolved_registry
from fastapi_canon.error.catalog import problem_schema
from fastapi_canon.integrations.websockets.errors import (
    CanonBinding,
    ProtocolDefinitionError,
    RpcError,
    contract_of,
)
from fastapi_canon.integrations.websockets.protocol import (
    RpcEventOverflow,
    RpcMethodDefinition,
    RpcNotificationDefinition,
    RpcProtocol,
    RpcSubscriptionDefinition,
)
from fastapi_canon.integrations.websockets.request_metadata import (
    REQUEST_METADATA_CAPABILITY,
)
from fastapi_canon.integrations.websockets.schema.components import (
    SchemaKey,
    components,
    described,
    type_name,
)

OPENRPC_VERSION = "1.4.1"

type Server = Mapping[str, Any]


def render_openrpc(
    protocol: RpcProtocol,
    *,
    title: str,
    description: str = "Typed JSON-RPC API.",
    servers: Iterable[Server] = (),
    binary_streams: Iterable[Mapping[str, Any]] = (),
    sockets: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Render the protocol as an OpenRPC 1.4.1 document."""
    server_documents = tuple(dict(server) for server in servers)
    server_lookup = _server_lookup(server_documents)
    _validate_server_references(protocol, server_lookup)
    raw_schemas, params_names, raw_outputs, envelopes = components(protocol)
    for operation in chain[
        RpcMethodDefinition | RpcNotificationDefinition | RpcSubscriptionDefinition
    ](protocol.methods, protocol.notifications, protocol.subscriptions):
        for error in operation.raises:
            binding = contract_of(error)
            if not isinstance(binding, CanonBinding):
                continue
            name = binding.definition.effective_schema_name
            schema = problem_schema(
                resolved_registry(binding.registry), binding.definition
            )
            schema.pop("$id", None)
            schema["x-canon-problem"] = True
            definitions = schema.pop("$defs", {})

            for key, value in {
                name: _prefix_problem_refs(schema, name),
                **{
                    name + key: _prefix_problem_refs(value, name)
                    for key, value in definitions.items()
                },
            }.items():
                if key in raw_schemas and raw_schemas[key] != value:
                    raise ProtocolDefinitionError(
                        f"Conflicting canonical problem schema {key!r}"
                    )
                raw_schemas[key] = value
    schemas = _rewrite_refs(raw_schemas)
    outputs: dict[SchemaKey, dict[str, Any]] = _rewrite_refs(raw_outputs)
    document = {
        "openrpc": OPENRPC_VERSION,
        "info": {
            "title": title,
            "version": f"{protocol.version}.0.0",
            "description": description,
        },
        "servers": list(server_documents),
        "methods": [
            _method(
                method,
                schemas,
                server_lookup,
                params_name=params_names.get(method.name),
                request_name=envelopes[("method", method.name)],
                outputs=outputs,
            )
            for method in protocol.methods
        ],
        "components": {"schemas": schemas},
        "x-rpc-protocol-version": protocol.version,
        "x-rpc-heartbeat": {"method": "$/ping", "params": {}, "result": None},
        "x-rpc-request-metadata": deepcopy(REQUEST_METADATA_CAPABILITY),
        "x-rpc-request-cancellation": {
            "method": "$/cancelRequest",
            "notification": True,
            "params": {
                "type": "object",
                "properties": {"id": {"type": ["integer", "string"]}},
                "required": ["id"],
                "additionalProperties": False,
            },
            "error": {"code": -32800, "x-rpckit-code": "request_cancelled"},
        },
        "x-rpc-notifications": [
            described(
                _with_server(
                    {
                        "name": notification.name,
                        **(
                            {"x-rpc-event-overflow": notification.overflow.value}
                            if notification.overflow is not RpcEventOverflow.BLOCK
                            else {}
                        ),
                        **(
                            {"x-rpc-event-buffer": notification.buffer}
                            if notification.buffer is not None
                            else {}
                        ),
                        **_session(notification.session),
                        "payload": outputs[("notification", notification.name)],
                        "message": _ref(envelopes[("notification", notification.name)]),
                        **(
                            {
                                "errors": [
                                    _error(error, outputs)
                                    for error in notification.raises
                                ]
                            }
                            if notification.raises
                            else {}
                        ),
                    },
                    notification.server,
                    server_lookup,
                ),
                notification.summary,
            )
            for notification in protocol.notifications
        ],
        "x-rpc-streams": [
            described(
                _with_server(
                    {
                        "name": subscription.name,
                        **(
                            {"x-rpc-params-optional": True}
                            if subscription.params_default is not None
                            else {}
                        ),
                        **_session(subscription.session),
                        "open": f"{subscription.name}.open",
                        "cancel": f"{subscription.name}.cancel",
                        "id": "streamId",
                        "direction": "server-to-client",
                        "encoding": "json",
                        "overflow": "error",
                        "reconnect": {"default": "fail", "optIn": "restart"},
                        "params": (
                            _ref(params_names[subscription.name])
                            if subscription.name in params_names
                            else None
                        ),
                        "payload": outputs[("stream", subscription.name)],
                        **(
                            {
                                "errors": [
                                    _error(error, outputs)
                                    for error in subscription.raises
                                ]
                            }
                            if subscription.raises
                            else {}
                        ),
                    },
                    subscription.server,
                    server_lookup,
                ),
                subscription.summary,
            )
            for subscription in protocol.subscriptions
        ],
        "x-rpc-notification-types": [
            {"name": item.name, "payload": outputs[type_name(item.payload)]}
            for item in protocol.notification_types
        ],
    }
    streams = [dict(stream) for stream in binary_streams]
    if streams:
        document["x-rpckit-binary-streams"] = streams
    socket_documents = [dict(socket) for socket in sockets]
    definitions = {socket.name: socket for socket in protocol.sockets}
    for socket in socket_documents:
        definition = definitions.get(socket["name"])
        if definition is not None and definition.message_contract is not None:
            socket["messages"] = {
                direction: _ref(envelopes[(direction, definition.name)])
                for direction in ("client", "server")
            }
    if socket_documents:
        document["x-rpckit-sockets"] = socket_documents
    return document


def _method(
    method: RpcMethodDefinition,
    components: dict[str, Any],
    servers: Mapping[str, dict[str, Any]],
    *,
    params_name: str | None,
    request_name: str,
    outputs: Mapping[SchemaKey, dict[str, Any]],
) -> dict[str, Any]:
    document: dict[str, Any] = {"name": method.name}
    if method.params_default is not None:
        document["x-rpc-params-optional"] = True
    if method.idempotent:
        document["x-rpc-idempotent"] = True
    if method.has_timeout:
        document["x-rpc-request-timeout"] = method.timeout_seconds
    document |= _session(method.session)
    if method.summary is not None:
        document["summary"] = method.summary
    document |= {
        "paramStructure": "by-name",
        "params": _params(params_name, components),
        "result": {"name": "result", "schema": outputs[("method", method.name)]},
        "x-rpc-request-schema": _ref(request_name),
    }
    if params_name is not None:
        document["x-rpc-params-schema"] = _ref(params_name)
    if method.raises:
        document["errors"] = [_error(error, outputs) for error in method.raises]
    if method.server is not None:
        document["servers"] = [servers[method.server]]
    return document


def _session(session: str | None) -> dict[str, str]:
    """Name the namespace whose dedicated connection carries an operation."""
    return {} if session is None else {"x-rpc-session": session}


def _error(
    error: type[RpcError], outputs: Mapping[SchemaKey, dict[str, Any]]
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "code": int(error.rpc_code),
        "message": error.message,
        "x-rpckit-code": error.code,
    }
    binding = contract_of(error)
    if isinstance(binding, CanonBinding):
        document["x-canon-problem-schema"] = _ref(
            binding.definition.effective_schema_name
        )
        document["x-canon-problem-type"] = resolved_registry(
            binding.registry
        ).type_uri_for(binding.definition)
    if error.details_type is not None:
        document["x-rpckit-details-schema"] = outputs[type_name(error.details_type)]
    return document


def _server_lookup(
    servers: Iterable[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    lookup: dict[str, dict[str, Any]] = {}
    for server in servers:
        name = server.get("name")
        if not isinstance(name, str) or not name:
            raise ProtocolDefinitionError("OpenRPC servers need a non-empty name")
        if name in lookup:
            raise ProtocolDefinitionError(f"Duplicate OpenRPC server name: {name}")
        lookup[name] = server
    return lookup


def _validate_server_references(
    protocol: RpcProtocol,
    servers: Mapping[str, dict[str, Any]],
) -> None:
    references = [
        ("method", method.name, method.server)
        for method in protocol.methods
        if method.server is not None
    ]
    references.extend(
        ("notification", notification.name, notification.server)
        for notification in protocol.notifications
        if notification.server is not None
    )
    references.extend(
        ("subscription", item.name, item.server)
        for item in protocol.subscriptions
        if item.server is not None
    )
    missing = [reference for reference in references if reference[2] not in servers]
    if missing:
        details = ", ".join(
            f"{kind} {name!r} -> {server!r}" for kind, name, server in missing
        )
        raise ProtocolDefinitionError(
            f"RPC routes reference undeclared OpenRPC servers: {details}"
        )


def _with_server(
    document: dict[str, Any],
    server: str | None,
    servers: Mapping[str, dict[str, Any]],
) -> dict[str, Any]:
    if server is not None:
        document["servers"] = [servers[server]]
    return document


def _params(
    params_name: str | None,
    components: dict[str, Any],
) -> list[dict[str, Any]]:
    if params_name is None:
        return []
    schema = components[params_name]
    required = set(schema.get("required", ()))
    return [
        {"name": name, "required": name in required, "schema": member}
        for name, member in schema.get("properties", {}).items()
    ]


def _ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


def _rewrite_refs(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _rewrite_refs(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_rewrite_refs(item) for item in value]
    if isinstance(value, str) and value.startswith("#/$defs/"):
        return value.replace("#/$defs/", "#/components/schemas/", 1)
    return value


def _prefix_problem_refs(value: Any, prefix: str) -> Any:
    if isinstance(value, dict):
        return {
            key: f"#/$defs/{prefix}{item.removeprefix('#/$defs/')}"
            if key == "$ref" and isinstance(item, str) and item.startswith("#/$defs/")
            else _prefix_problem_refs(item, prefix)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_prefix_problem_refs(item, prefix) for item in value]
    return value
