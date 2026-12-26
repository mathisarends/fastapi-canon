from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from pydantic import BaseModel, JsonValue

from fastapi_canon.codegen.http_contract import HTTP_METHODS
from fastapi_canon.codegen.identifiers import typescript_fields, typescript_identifier
from fastapi_canon.codegen.openapi import (
    Document,
    is_event_stream,
    problem_uri,
    resolve_pointer,
    resolve_ref,
)
from fastapi_canon.codegen.templating import template_environment


class _Field(NamedTuple):
    wire: str
    name: str
    child: int
    required: bool


class _Tag(NamedTuple):
    wire: str
    name: str
    choices: list[tuple[str, int]]


class _Shape(BaseModel):
    fields: list[_Field] | None = None
    dictionary: int | None = None
    items: int | None = None
    prefix: list[int] | None = None
    all: list[int] | None = None
    one: list[int] | None = None
    tag: _Tag | None = None
    values: list[JsonValue] | None = None
    kind: str | None = None

    def links(self) -> set[int]:
        indices = {
            *(self.prefix or ()),
            *(self.all or ()),
            *(self.one or ()),
            *(field.child for field in self.fields or ()),
            self.items or 0,
            self.dictionary or 0,
        }
        indices.discard(0)
        return indices

    def renames(self) -> bool:
        return any(field.wire != field.name for field in self.fields or ())


def fields_module(documents: Mapping[str, Any]) -> str:
    fields = _Fields()
    _http(fields, documents["openapi"])
    if "openrpc" in documents:
        _websockets(fields, documents["openrpc"])
    return fields.render()


def _http(fields: _Fields, document: dict[str, Any]) -> None:
    fields.document = document
    _problems(fields)
    for raw in document.get("paths", {}).values():
        for method, operation in resolve_ref(document, raw).items():
            if method not in HTTP_METHODS:
                continue
            name = operation["operationId"]
            request = resolve_ref(document, operation.get("requestBody", {}))
            for media, body in request.get("content", {}).items():
                fields.add("body", name, body.get("schema"), variant=_media(media))
            for status, value in operation.get("responses", {}).items():
                response = resolve_ref(document, value)
                for media, content in response.get("content", {}).items():
                    if is_event_stream(media) and status.startswith("2"):
                        profile = operation.get("x-canon-stream") or {}
                        envelope = resolve_ref(
                            document,
                            profile.get(
                                "businessItemSchema", content.get("itemSchema", {})
                            ),
                        )
                        data = resolve_ref(
                            document, envelope.get("properties", {}).get("data", {})
                        )
                        fields.add("event", name, data.get("contentSchema"))
                    elif status.startswith("2"):
                        fields.add(
                            "response",
                            name,
                            content.get("schema"),
                            variant=f"{status}:{_media(media)}",
                        )


def _websockets(fields: _Fields, document: dict[str, Any]) -> None:
    fields.document = document
    _problems(fields)
    for method in document.get("methods", ()):
        name = method["name"]
        params = method.get("x-canon-params-schema")
        if params is None:
            params = {
                "properties": {
                    p["name"]: p.get("schema", {}) for p in method.get("params", ())
                }
            }
        fields.add("params", name, params)
        fields.add("result", name, method.get("result", {}).get("schema"))
    for stream in document.get("x-canon-streams", ()):
        fields.add("params", stream["name"], stream.get("params"))
        fields.add("payload", stream["name"], stream.get("payload"))
    for socket in document.get("x-canon-sockets", ()):
        messages = socket.get("messages", {})
        fields.add("send", socket["name"], messages.get("client"))
        fields.add("receive", socket["name"], messages.get("server"))


def _problems(fields: _Fields) -> None:
    schemas = fields.document.get("components", {}).get("schemas", {})
    for schema in schemas.values():
        if isinstance(schema, dict) and schema.get("x-canon-problem"):
            uri = problem_uri(schema)
            if uri is not None:
                fields.add("problem", uri, schema)


def _media(name: str) -> str:
    return name.partition(";")[0].strip().lower()


class _Fields:
    def __init__(self) -> None:
        self._shapes: list[_Shape] = [_Shape()]
        self._roots: dict[str, int] = {}
        self.document: Document = {}
        self._indices: dict[int, tuple[object, int]] = {}

    def add(
        self, channel: str, name: str, schema: object, *, variant: str = ""
    ) -> None:
        index = self._shape(schema)
        if index:
            key = json.dumps(
                [channel, name, variant], separators=(",", ":"), ensure_ascii=False
            )
            self._roots[key] = index

    def render(self) -> str:
        env = template_environment("fastapi_canon.codegen", trim_blocks=True)
        edges = [shape.links() for shape in self._shapes]
        parents: list[set[int]] = [set() for _ in edges]
        for index, targets in enumerate(edges):
            for target in targets:
                parents[target].add(index)
        changed = _reachable(
            parents, (i for i, shape in enumerate(self._shapes) if shape.renames())
        )
        roots = [
            (key, index)
            for key, index in sorted(self._roots.items())
            if index in changed
        ]
        active = _reachable(edges, (index for _, index in roots))
        self._validate_intersections(active)
        shapes = {
            index: self._shapes[index].model_dump(exclude_none=True)
            for index in sorted(active)
        }
        return env.get_template("app-fields.ts.j2").render(
            shapes=json.dumps(shapes, indent=2),
            roots=json.dumps(roots, indent=2),
        )

    def _validate_intersections(self, active: set[int]) -> None:
        edges = [set(shape.all or ()) for shape in self._shapes]
        for index in sorted(active):
            if edges[index]:
                wires: dict[str, None] = {}
                for part in sorted(_reachable(edges, [index])):
                    for field in self._shapes[part].fields or ():
                        wires[field.wire] = None
                typescript_fields(wires, owner="allOf")

    def _shape(self, schema: object) -> int:  # noqa: C901, PLR0912 -- one branch per schema form
        if not isinstance(schema, dict) or not schema:
            return 0
        if known := self._indices.get(id(schema)):
            return known[1]
        if schema.keys() == {"$ref"}:
            return self._shape(resolve_pointer(self.document, schema["$ref"]))
        node = _Shape()
        index = len(self._shapes)
        self._shapes.append(node)
        self._indices[id(schema)] = (schema, index)
        if isinstance(schema.get("type"), str):
            node.kind = schema["type"]
        if "const" in schema:
            node.values = [schema["const"]]
        elif isinstance(schema.get("enum"), list):
            node.values = schema["enum"]
        if properties := schema.get("properties"):
            names = typescript_fields(properties, owner=schema.get("title", "object"))
            required = set(schema.get("required", ()))
            node.fields = [
                _Field(wire, names[wire], self._shape(child), wire in required)
                for wire, child in properties.items()
            ]
        if additional := self._shape(schema.get("additionalProperties")):
            node.dictionary = additional
        if items := self._shape(schema.get("items")):
            node.items = items
        if prefix := schema.get("prefixItems"):
            node.prefix = [self._shape(item) for item in prefix]
        if members := schema.get("oneOf") or schema.get("anyOf"):
            node.one = [self._shape(member) for member in members]
            if discriminator := schema.get("discriminator"):
                wire = discriminator["propertyName"]
                refs = {
                    member["$ref"]: child
                    for member, child in zip(members, node.one, strict=True)
                    if isinstance(member, dict) and "$ref" in member
                }
                choices = [
                    (value, refs[ref])
                    for value, ref in discriminator.get("mapping", {}).items()
                    if ref in refs
                ]
                node.tag = _Tag(wire, typescript_identifier(wire), choices)
        parts = [self._shape(member) for member in schema.get("allOf", ())]
        if ref := schema.get("$ref"):
            parts.append(self._shape(resolve_pointer(self.document, ref)))
        if parts:
            node.all = parts
        return index


def _reachable(edges: list[set[int]], start: Iterable[int]) -> set[int]:
    reached: set[int] = set()
    pending = list(start)
    while pending:
        index = pending.pop()
        if index not in reached:
            reached.add(index)
            pending.extend(edges[index] - reached)
    return reached
