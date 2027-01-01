from collections.abc import Iterable, Mapping
from copy import deepcopy
from itertools import chain
from typing import Any

from fastapi_canon.error import AnyError, ErrorCatalog
from fastapi_canon.error.catalog import problem_schema
from fastapi_canon.websockets.documents import (
    ContentDocument,
    ErrorDocument,
    InputKey,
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
    CallErrorCode,
    ProtocolDefinitionError,
)
from fastapi_canon.websockets.protocol import (
    MethodDefinition,
    ServiceProtocol,
    SubscriptionDefinition,
)
from fastapi_canon.websockets.request_metadata import (
    REQUEST_METADATA_CAPABILITY,
)

from .components import (
    SchemaKey,
    components,
)

OPENRPC_VERSION = "1.4.1"

type Connection = Mapping[str, Any]


def render_openrpc(
    protocol: ServiceProtocol,
    *,
    title: str,
    description: str = "Typed JSON-RPC API.",
    connections: Iterable[Connection] = (),
    binary_streams: Iterable[Mapping[str, Any]] = (),
    sockets: Iterable[Mapping[str, Any]] = (),
    registry: ErrorCatalog | None = None,
    input_types: Mapping[InputKey, Any] = {},
) -> JsonObject:
    catalog = protocol.error_registry if registry is None else registry
    raw_schemas, params_names, raw_outputs, envelopes, raw_inputs = components(
        protocol, input_types
    )
    inputs: dict[InputKey, JsonObject] = _rewrite_refs(raw_inputs)
    connection_documents = _typed_inputs(connections, inputs)
    connection_lookup = _connection_lookup(connection_documents)
    _validate_connection_references(protocol, connection_lookup)
    for error in protocol.error_registry:
        _add_problem_schemas(raw_schemas, error, catalog)
    schemas = _rewrite_refs(raw_schemas)
    outputs: dict[SchemaKey, JsonObject] = _rewrite_refs(raw_outputs)
    document: dict[str, Any] = {
        "openrpc": OPENRPC_VERSION,
        "info": {
            "title": title,
            "version": f"{protocol.version}.0.0",
            "description": description,
        },
        "servers": connection_documents,
        "methods": [
            _method(
                method,
                schemas,
                connection_lookup,
                params_name=params_names.get(method.name),
                request_name=envelopes[("method", method.name)],
                outputs=outputs,
                registry=catalog,
            )
            for method in protocol.methods
        ],
        "components": {"schemas": schemas},
        "x-canon-protocol-version": protocol.version,
        "x-canon-heartbeat": {"method": "$/ping", "params": {}, "result": None},
        "x-canon-request-metadata": deepcopy(REQUEST_METADATA_CAPABILITY),
        "x-canon-request-cancellation": {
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
        "x-canon-streams": [
            _subscription(
                subscription,
                params_names,
                connection_lookup,
                outputs=outputs,
                registry=catalog,
            )
            for subscription in protocol.subscriptions
        ],
    }
    streams = _typed_inputs(binary_streams, inputs)
    if streams:
        document["x-canon-binary-streams"] = streams
    socket_documents: list[dict[str, Any]] = _typed_inputs(sockets, inputs)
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


def _typed_inputs(
    endpoints: Iterable[Mapping[str, Any]], inputs: Mapping[InputKey, JsonObject]
) -> list[JsonObject]:
    documents: list[dict[str, Any]] = [deepcopy(dict(item)) for item in endpoints]
    for document in documents:
        variables, query = document.get("variables", {}), document.get("query", {})
        for name, item in chain(variables.items(), query.items()):
            schema = inputs.get(InputKey(document["url"], name))
            if schema is not None:
                item["schema"] = {**schema, **item.get("schema", {})}
    return documents


def _add_problem_schemas(
    schemas: dict[str, JsonObject], error: AnyError, registry: ErrorCatalog
) -> None:
    name = error.effective_schema_name
    problem = problem_schema(registry, error)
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
    method: MethodDefinition,
    components: dict[str, Any],
    connections: Mapping[str, JsonObject],
    *,
    params_name: str | None,
    request_name: str,
    outputs: Mapping[SchemaKey, JsonObject],
    registry: ErrorCatalog,
) -> MethodDocument:
    options: MethodOptions = {}
    if method.params_default is not None:
        options["x-canon-params-optional"] = True
    if method.idempotent:
        options["x-canon-idempotent"] = True
    if method.has_timeout:
        options["x-canon-request-timeout"] = method.timeout_seconds
    if method.session is not None:
        options["x-canon-session"] = method.session
    if method.summary is not None:
        options["summary"] = method.summary
    references: MethodReferences = {}
    if params_name is not None:
        references["x-canon-params-schema"] = _ref(params_name)
    if method.raises:
        references["errors"] = [_error(error, registry) for error in method.raises]
    if method.connection is not None:
        references["servers"] = [connections[method.connection]]
    return {
        "name": method.name,
        **options,
        "paramStructure": "by-name",
        "params": _params(params_name, components),
        "result": {"name": "result", "schema": outputs[("method", method.name)]},
        "x-canon-request-schema": _ref(request_name),
        **references,
    }


def _subscription(
    subscription: SubscriptionDefinition,
    params_names: Mapping[str, str],
    connections: Mapping[str, JsonObject],
    *,
    outputs: Mapping[SchemaKey, JsonObject],
    registry: ErrorCatalog,
) -> SubscriptionDocument:
    options: SubscriptionOptions = {}
    if subscription.params_default is not None:
        options["x-canon-params-optional"] = True
    if subscription.session is not None:
        options["x-canon-session"] = subscription.session
    references: SubscriptionReferences = {}
    if subscription.raises:
        references["errors"] = [
            _error(error, registry) for error in subscription.raises
        ]
    if subscription.connection is not None:
        references["servers"] = [connections[subscription.connection]]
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
        "reconnect": {
            "default": "fail",
            "optIn": "resume"
            if subscription.resume_parameter is not None
            else "restart",
        },
        "params": None if params_name is None else _ref(params_name),
        "payload": outputs[("stream", subscription.name)],
        **references,
    }


def _error(error: AnyError, registry: ErrorCatalog) -> ErrorDocument:
    return {
        "code": int(CallErrorCode.SERVER_ERROR),
        "message": error.title,
        "x-canon-code": error.code,
        "x-canon-problem-schema": _ref(error.effective_schema_name),
        "x-canon-problem-type": registry.type_uri_for(error),
    }


def _connection_lookup(connections: Iterable[JsonObject]) -> dict[str, JsonObject]:
    lookup: dict[str, JsonObject] = {}
    for connection in connections:
        name = connection.get("name")
        if not isinstance(name, str) or not name:
            raise ProtocolDefinitionError("OpenRPC connections need a non-empty name")
        if name in lookup:
            raise ProtocolDefinitionError(f"Duplicate OpenRPC connection name: {name}")
        lookup[name] = connection
    return lookup


def _validate_connection_references(
    protocol: ServiceProtocol,
    connections: Mapping[str, JsonObject],
) -> None:
    references = [
        ("method", method.name, method.connection)
        for method in protocol.methods
        if method.connection is not None
    ]
    references.extend(
        ("message stream", item.name, item.connection)
        for item in protocol.subscriptions
        if item.connection is not None
    )
    missing = [reference for reference in references if reference[2] not in connections]
    if missing:
        details = ", ".join(
            f"{kind} {name!r} -> {connection!r}" for kind, name, connection in missing
        )
        raise ProtocolDefinitionError(
            f"WebSocket operations reference undeclared OpenRPC connections: {details}"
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
