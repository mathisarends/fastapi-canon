import re
from collections import Counter
from collections.abc import Mapping
from enum import Enum
from hashlib import sha256
from itertools import chain
from typing import Any, Literal, NamedTuple, TypeAliasType, get_args

from pydantic import AliasChoices, BaseModel, TypeAdapter, create_model
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaMode, JsonSchemaValue
from pydantic_core import core_schema

from fastapi_canon.openapi import AnnotateBrands
from fastapi_canon.websockets.documents import (
    InputKey,
    JsonObject,
    SchemaReference,
)
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.protocol import (
    MethodDefinition,
    ServiceProtocol,
    SubscriptionDefinition,
)

EMPTY_PARAMS_SCHEMA: dict[str, Any] = {
    "additionalProperties": False,
    "type": "object",
}


type EnvelopeKey = tuple[Literal["method", "client", "server"], str]
type SchemaKey = str | EnvelopeKey | InputKey | tuple[Literal["stream"], str]


_SOCKET_MODES: tuple[tuple[Literal["client", "server"], JsonSchemaMode], ...] = (
    ("client", "validation"),
    ("server", "serialization"),
)


class SchemaComponents(NamedTuple):
    schemas: dict[str, JsonObject]
    params: dict[str, str]
    outputs: dict[SchemaKey, JsonObject]
    envelopes: dict[EnvelopeKey, str]
    inputs: dict[InputKey, JsonObject]


def components(
    protocol: ServiceProtocol, input_types: Mapping[InputKey, Any]
) -> SchemaComponents:
    annotations = _output_annotations(protocol)
    sources: list[_SchemaInput] = [
        _SchemaInput(name, "serialization", annotation)
        for name, annotation in annotations.items()
    ]
    params_models = _params_models(protocol, reserved_names=set(annotations))
    for model in params_models.values():
        _add(annotations, model)
    sources.extend(
        _SchemaInput(model.__name__, "validation", model)
        for model in dict.fromkeys(params_models.values())
    )
    sources.extend(
        _SchemaInput(("method", method.name), "serialization", method.result)
        for method in protocol.methods
    )
    sources.extend(
        _SchemaInput(("stream", stream.name), "serialization", stream.payload)
        for stream in protocol.subscriptions
    )
    for socket in protocol.sockets:
        if messages := socket.message_contract:
            sources.extend(
                [
                    _SchemaInput(
                        ("client", socket.name),
                        "validation",
                        messages.incoming,
                        messages.client,
                    ),
                    _SchemaInput(
                        ("server", socket.name),
                        "serialization",
                        messages.outgoing,
                        messages.server,
                    ),
                ]
            )
    sources.extend(
        _SchemaInput(key, "validation", annotation)
        for key, annotation in input_types.items()
    )
    adapters = [
        (source.key, source.mode, source.adapter or TypeAdapter(source.annotation))
        for source in sources
    ]
    roots, root = TypeAdapter.json_schemas(adapters, schema_generator=_WireJsonSchema)
    definitions: dict[str, Any] = root.get("$defs", {})
    brands = AnnotateBrands(definitions)
    for source in sources:
        brands(
            source.annotation,
            roots[source.key, source.mode],
            output=source.mode == "serialization",
        )
    params_names = {
        operation: roots[(model.__name__, "validation")]["$ref"].removeprefix(
            "#/$defs/"
        )
        for operation, model in params_models.items()
    }
    envelopes = _envelope_names(protocol, definitions)
    for method in protocol.methods:
        name = envelopes[("method", method.name)]
        definitions[name] = _request_schema(
            method, definitions, name=name, params_name=params_names.get(method.name)
        )
    outputs = {
        key: schema for (key, mode), schema in roots.items() if mode == "serialization"
    }
    for socket in protocol.sockets:
        if socket.message_contract is not None:
            for direction, mode in _SOCKET_MODES:
                key = (direction, socket.name)
                definitions[envelopes[key]] = roots[(key, mode)]
    inputs = {key: roots[(key, "validation")] for key in input_types}
    return SchemaComponents(definitions, params_names, outputs, envelopes, inputs)


# smelt: ignore-next[typing/untyped-dict-return] -- type names to types; TypeAdapter rejects a narrower union
def _output_annotations(protocol: ServiceProtocol) -> dict[str, Any]:
    annotations: dict[str, Any] = {}
    for method in protocol.methods:
        _add_result_types(annotations, method.result)
    for subscription in protocol.subscriptions:
        _add_result_types(annotations, subscription.payload)
    return annotations


def _params_models(
    protocol: ServiceProtocol, *, reserved_names: set[str]
) -> dict[str, type[BaseModel]]:
    params: dict[str, type[BaseModel]] = {}
    generated: dict[str, type[BaseModel]] = {}
    for operation in chain[MethodDefinition | SubscriptionDefinition](
        protocol.methods, protocol.subscriptions
    ):
        if operation.params is None:
            continue
        params[operation.name] = operation.params
        if operation.params_fields:
            generated[operation.name] = operation.params
        else:
            reserved_names.add(operation.params.__name__)

    counts = Counter(model.__name__ for model in generated.values())
    used = reserved_names.union(counts)
    for operation_name, model in sorted(generated.items()):
        name = model.__name__
        if counts[name] == 1 and name not in reserved_names:
            continue
        candidate = _distinct_schema_name(name, operation_name, used)
        params[operation_name] = create_model(candidate, __base__=model)
        used.add(candidate)
    return params


def _add_result_types(annotations: dict[str, Any], annotation: Any) -> None:
    if isinstance(annotation, TypeAliasType) or (
        isinstance(annotation, type) and issubclass(annotation, (BaseModel, Enum))
    ):
        _add(annotations, annotation)
        return
    for argument in get_args(annotation):
        _add_result_types(annotations, argument)


def _add(annotations: dict[str, Any], annotation: Any) -> None:
    name = annotation.__name__
    existing = annotations.get(name)
    if existing is not None and existing != annotation:
        raise ProtocolDefinitionError(f"Duplicate protocol schema name: {name}")
    annotations[name] = annotation


def _envelope_names(
    protocol: ServiceProtocol, definitions: dict[str, Any]
) -> dict[EnvelopeKey, str]:
    preferred: dict[EnvelopeKey, str] = {
        ("method", item.name): item.request_name for item in protocol.methods
    }
    for socket in protocol.sockets:
        if socket.message_contract is not None:
            for direction, _ in _SOCKET_MODES:
                preferred[(direction, socket.name)] = (
                    _pascal_name(socket.name) + direction.title() + "Message"
                )
    counts = Counter(preferred.values())
    used = set(definitions).union(counts)
    for key, name in sorted(preferred.items()):
        if name in definitions or counts[name] > 1:
            preferred[key] = _distinct_schema_name(name, key[1], used)
            used.add(preferred[key])
    return preferred


def _pascal_name(name: str) -> str:
    parts = (part for part in re.split(r"[^a-zA-Z0-9]+", name) if part)
    return "".join(part.capitalize() for part in parts)


def _distinct_schema_name(name: str, operation: str, used: set[str]) -> str:
    digest = sha256(operation.encode()).hexdigest()[:12]
    candidate = f"{name}For{digest}"
    while candidate in used:
        candidate += "X"
    return candidate


def _request_schema(
    method: MethodDefinition,
    definitions: dict[str, Any],
    *,
    name: str,
    params_name: str | None,
) -> JsonObject:
    required = ["jsonrpc", "method"]
    params: Mapping[str, Any] = EMPTY_PARAMS_SCHEMA
    if params_name is not None:
        params = _ref(params_name)
        if method.params_default is None and definitions[params_name].get("required"):
            required.append("params")
    schema: dict[str, Any] = {
        "additionalProperties": False,
        "type": "object",
        "title": name,
        "properties": {
            "jsonrpc": {"const": "2.0", "type": "string"},
            "id": {
                "anyOf": [
                    {"type": "string"},
                    {"type": "integer"},
                    {"type": "null"},
                ],
                "default": None,
            },
            "method": {"const": method.name, "type": "string"},
            "params": params,
            "meta": {
                "type": "object",
                "additionalProperties": {"type": "string", "maxLength": 4096},
                "propertyNames": {"enum": ["traceparent", "tracestate", "baggage"]},
                "maxProperties": 3,
                "x-canon-max-bytes": 4096,
            },
        },
        "required": required,
    }
    if method.summary is not None:
        schema["description"] = method.summary
    return schema


def _ref(name: str) -> SchemaReference:
    return {"$ref": f"#/$defs/{name}"}


class _SchemaInput(NamedTuple):
    key: SchemaKey
    mode: JsonSchemaMode
    annotation: Any
    adapter: TypeAdapter[Any] | None = None


class _WireJsonSchema(GenerateJsonSchema):
    def model_schema(self, schema: core_schema.ModelSchema) -> JsonSchemaValue:
        previous = self.by_alias
        self.by_alias = self.mode != "validation" or schema["cls"].model_config.get(
            "validate_by_alias", True
        )
        try:
            _check_wire_fields(schema["cls"], self.mode, by_alias=self.by_alias)
            return super().model_schema(schema)
        finally:
            self.by_alias = previous


def _check_wire_fields(
    model: type[BaseModel], mode: JsonSchemaMode, *, by_alias: bool
) -> None:
    names: dict[str, str] = {}
    for name, field in model.model_fields.items():
        if mode == "serialization" and field.exclude:
            continue
        wire_name = name
        if mode == "serialization":
            wire_name = field.serialization_alias or name
        elif by_alias and field.validation_alias is not None:
            alias = field.validation_alias
            if isinstance(alias, str):
                wire_name = alias
            else:
                paths = (
                    alias.convert_to_aliases()
                    if isinstance(alias, AliasChoices)
                    else [alias.path]
                )
                flat = next(
                    (
                        path[0]
                        for path in paths
                        if len(path) == 1 and isinstance(path[0], str)
                    ),
                    None,
                )
                if flat is not None:
                    wire_name = flat
                elif not model.model_config.get("validate_by_name"):
                    raise ProtocolDefinitionError(
                        f"Model {model.__name__}.{name} needs a flat validation "
                        "alias or validate_by_name=True for named method params"
                    )
        previous = names.setdefault(wire_name, name)
        if previous != name:
            raise ProtocolDefinitionError(
                f"Model {model.__name__} maps both {previous!r} and {name!r} "
                f"to wire field {wire_name!r}"
            )
