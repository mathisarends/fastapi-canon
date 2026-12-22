from collections.abc import Iterable, Mapping
from copy import deepcopy
from itertools import chain
from typing import Any

from fastapi_canon.error import resolved_registry
from fastapi_canon.error.catalog import problem_schema
from fastapi_canon.websockets.documents import (
    ContentDocument,
    ErrorDocument,
    JsonObject,
    MethodDocument,
    MethodOptions,
    MethodReferences,
    SchemaReference,
    SubscriptionDocument,
    SubscriptionOptions,
    SubscriptionReferences,
)
from fastapi_canon.websockets.errors import (
    CanonBinding,
    ProtocolDefinitionError,
    RpcError,
    contract_of,
)
from fastapi_canon.websockets.protocol import (
    RpcMethodDefinition,
    RpcProtocol,
    RpcSubscriptionDefinition,
)
from fastapi_canon.websockets.request_metadata import (
    REQUEST_METADATA_CAPABILITY,
)

from .components import (
    SchemaKey,
    components,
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
) -> JsonObject:
    server_documents = tuple(dict(server) for server in servers)
    server_lookup = _server_lookup(server_documents)
    _validate_server_references(protocol, server_lookup)
    raw_schemas, params_names, raw_outputs, envelopes = components(protocol)
    for operation in chain[RpcMethodDefinition | RpcSubscriptionDefinition](
        protocol.methods, protocol.subscriptions
    ):
        for error in operation.raises:
            binding = contract_of(error)
            if isinstance(binding, CanonBinding):
                _add_problem_schemas(raw_schemas, binding)
    schemas = _rewrite_refs(raw_schemas)
    outputs: dict[SchemaKey, JsonObject] = _rewrite_refs(raw_outputs)
    document: dict[str, Any] = {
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
            "error": {"code": -32800, "x-canon-code": "request_cancelled"},
        },
        "x-rpc-notifications": [],
        "x-rpc-streams": [
            _subscription(subscription, params_names, server_lookup, outputs=outputs)
            for subscription in protocol.subscriptions
        ],
        "x-rpc-notification-types": [],
    }
    streams = [dict(stream) for stream in binary_streams]
    if streams:
        document["x-canon-binary-streams"] = streams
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
        document["x-canon-sockets"] = socket_documents
    return document


def _add_problem_schemas(schemas: dict[str, JsonObject], binding: CanonBinding) -> None:
    name = binding.definition.effective_schema_name
    problem = problem_schema(resolved_registry(binding.registry), binding.definition)
    problem.pop("$id", None)
    problem["x-canon-problem"] = True
    definitions = problem.pop("$defs", {})
    additions: dict[str, JsonObject] = {
        name: _prefix_problem_refs(problem, name),
        **{
            name + key: _prefix_problem_refs(definition, name)
            for key, definition in definitions.items()
        },
    }
    for key, schema in additions.items():
        if key in schemas and schemas[key] != schema:
            raise ProtocolDefinitionError(
                f"Conflicting canonical problem schema {key!r}"
            )
        schemas[key] = schema


def _method(
    method: RpcMethodDefinition,
    components: dict[str, Any],
    servers: Mapping[str, JsonObject],
    *,
    params_name: str | None,
    request_name: str,
    outputs: Mapping[SchemaKey, JsonObject],
) -> MethodDocument:
    options: MethodOptions = {}
    if method.params_default is not None:
        options["x-rpc-params-optional"] = True
    if method.idempotent:
        options["x-rpc-idempotent"] = True
    if method.has_timeout:
        options["x-rpc-request-timeout"] = method.timeout_seconds
    if method.session is not None:
        options["x-rpc-session"] = method.session
    if method.summary is not None:
        options["summary"] = method.summary
    references: MethodReferences = {}
    if params_name is not None:
        references["x-rpc-params-schema"] = _ref(params_name)
    if method.raises:
        references["errors"] = [_error(error, outputs) for error in method.raises]
    if method.server is not None:
        references["servers"] = [servers[method.server]]
    return {
        "name": method.name,
        **options,
        "paramStructure": "by-name",
        "params": _params(params_name, components),
        "result": {"name": "result", "schema": outputs[("method", method.name)]},
        "x-rpc-request-schema": _ref(request_name),
        **references,
    }


def _subscription(
    subscription: RpcSubscriptionDefinition,
    params_names: Mapping[str, str],
    servers: Mapping[str, JsonObject],
    *,
    outputs: Mapping[SchemaKey, JsonObject],
) -> SubscriptionDocument:
    options: SubscriptionOptions = {}
    if subscription.params_default is not None:
        options["x-rpc-params-optional"] = True
    if subscription.session is not None:
        options["x-rpc-session"] = subscription.session
    references: SubscriptionReferences = {}
    if subscription.raises:
        references["errors"] = [_error(error, outputs) for error in subscription.raises]
    if subscription.server is not None:
        references["servers"] = [servers[subscription.server]]
    if subscription.summary is not None:
        references["summary"] = subscription.summary
    params_name = params_names.get(subscription.name)
    return {
        "name": subscription.name,
        **options,
        "open": f"{subscription.name}.open",
        "cancel": f"{subscription.name}.cancel",
        "id": "streamId",
        "direction": "server-to-client",
        "encoding": "json",
        "overflow": "error",
        "reconnect": {"default": "fail", "optIn": "restart"},
        "params": None if params_name is None else _ref(params_name),
        "payload": outputs[("stream", subscription.name)],
        **references,
    }


def _error(
    error: type[RpcError], outputs: Mapping[SchemaKey, JsonObject]
) -> ErrorDocument:
    document: ErrorDocument = {
        "code": int(error.rpc_code),
        "message": error.message,
        "x-canon-code": error.code,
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
        document["x-canon-details-schema"] = outputs[type_name(error.details_type)]
    return document


def _server_lookup(servers: Iterable[JsonObject]) -> dict[str, JsonObject]:
    lookup: dict[str, JsonObject] = {}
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
    servers: Mapping[str, JsonObject],
) -> None:
    references = [
        ("method", method.name, method.server)
        for method in protocol.methods
        if method.server is not None
    ]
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


def _params(
    params_name: str | None,
    components: dict[str, Any],
) -> list[ContentDocument]:
    if params_name is None:
        return []
    schema = components[params_name]
    required = set(schema.get("required", ()))
    return [
        {"name": name, "required": name in required, "schema": member}
        for name, member in schema.get("properties", {}).items()
    ]


def _ref(name: str) -> SchemaReference:
    return {"$ref": f"#/components/schemas/{name}"}


def _rewrite_refs(value: Any) -> Any:
    match value:
        case dict():
            return {key: _rewrite_refs(item) for key, item in value.items()}
        case list():
            return [_rewrite_refs(item) for item in value]
        case str() if value.startswith("#/$defs/"):
            return value.replace("#/$defs/", "#/components/schemas/", 1)
    return value


def _prefix_problem_refs(value: Any, prefix: str) -> Any:
    match value:
        case dict():
            prefixed: dict[str, Any] = {}
            for key, item in value.items():
                if (
                    key == "$ref"
                    and isinstance(item, str)
                    and item.startswith("#/$defs/")
                ):
                    prefixed[key] = f"#/$defs/{prefix}{item.removeprefix('#/$defs/')}"
                else:
                    prefixed[key] = _prefix_problem_refs(item, prefix)
            return prefixed
        case list():
            return [_prefix_problem_refs(item, prefix) for item in value]
    return value
