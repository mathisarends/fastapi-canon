import json
from collections.abc import Iterator, Mapping, Set
from dataclasses import dataclass, field
from itertools import chain
from typing import Any, NamedTuple, Self

from fastapi_canon.codegen.errors import (
    ClientNameError,
    UnsupportedContractError,
    located,
)
from fastapi_canon.codegen.http_contract import (
    HttpEndpoint,
    HttpRequest,
    http_endpoints,
)
from fastapi_canon.codegen.identifiers import (
    operation_path,
    python_identifier,
    schema_name,
)
from fastapi_canon.codegen.openapi import (
    STRING_FORMATS,
    OpenApiTypes,
    PythonModels,
    Reference,
    Scalar,
    StringEnum,
    enum_declarations,
    resolve_ref,
)
from fastapi_canon.errors import CanonError
from fastapi_canon.sse.codegen import Contract

NAMESPACE_IMPORTS = {
    "collections.abc": ("AsyncIterable", "AsyncIterator", "Mapping"),
    "contextlib": ("AbstractAsyncContextManager", "asynccontextmanager"),
    "types": ("NoneType",),
    "typing": ("TYPE_CHECKING", "Literal", "Never"),
    "uuid": ("UUID",),
    "pydantic": ("JsonValue",),
    ".formats": ("DateTime",),
    ".webrtc": ("SignalingPeer",),
    ".options": (
        "DEFAULT",
        "UNSET",
        "Response",
        "Timeout",
        "Unset",
        "parameter",
    ),
}
_FORM_TYPES = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
}
_NAMESPACE_IMPORTS = {
    "Context",
    "Future",
    "WebSocketClient",
    "WebSocketConnectionState",
    *chain.from_iterable(NAMESPACE_IMPORTS.values()),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class PythonMethod:
    source: str
    path: tuple[str, ...]
    binding: str = ""
    socket: str = ""
    webrtc: str = ""
    url: Self | None = None
    session: tuple[str, ...] = ()
    connection: str = ""
    path_variables: Mapping[str, str] = field(default_factory=dict)
    imports: frozenset[str] = frozenset()
    models: frozenset[str] = frozenset()
    form: str = ""
    annotations: Mapping[str, Set[str]] = field(default_factory=dict)
    signature: tuple[str, ...] = ()
    returns: str = ""
    verb: str = ""
    arguments: tuple[str, ...] = ()


class _ResponseShape(NamedTuple):
    annotation: str
    stream: bool
    options: str


def python_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def mapping(prefix: str, entries: list[str], *, indent: int = 12) -> str:
    flat = prefix + "{" + ", ".join(entries) + "}"
    if "\n" not in flat and indent + len(flat) + 1 <= 88:
        return flat
    space = " " * indent
    lines = [f"{space}    {entry}," for entry in entries]
    return "\n".join([prefix + "{", *lines, space + "}"])


class PythonHttp:
    def __init__(self, document: dict[str, Any], models: PythonModels) -> None:
        types = OpenApiTypes(document)
        shared = set(models.declarations)
        self.problems: dict[str, str] = {}
        self.forms: dict[str, dict[str, str] | None] = {}
        self.methods = [
            self._method(endpoint, types, models)
            for endpoint in http_endpoints(document)
        ]
        _merge_models(models, types, shared)

    def _method(
        self, endpoint: HttpEndpoint, types: OpenApiTypes, models: PythonModels
    ) -> PythonMethod:
        method = _HttpMethod(endpoint, types, models, forms=self.forms)
        try:
            rendered = method.render()
            method.collect_problems(self.problems)
        except (CanonError, ValueError) as error:
            location = f"{endpoint.method.upper()} {endpoint.path}"
            raise located(error, location) from error
        return rendered


class ProblemType(NamedTuple):
    uri: str
    model: str
    name: str
    embedded: str | None


def problem_types(http: PythonHttp, streams: Contract) -> list[ProblemType]:
    problems = http.problems.copy()
    embedded: dict[str, str] = {}
    for operation in streams.operations:
        for uri, payload in operation.http_problems:
            if (
                isinstance(payload, Reference)
                and problems.setdefault(uri, payload.name) != payload.name
            ):
                raise UnsupportedContractError(
                    f"Conflicting HTTP problem models for {uri}"
                )
        for uri, payload in operation.problems:
            if (
                isinstance(payload, Reference)
                and embedded.setdefault(uri, payload.name) != payload.name
            ):
                raise UnsupportedContractError(
                    f"Conflicting event stream problem models for {uri}"
                )
    return [
        ProblemType(
            uri, model, model.removesuffix("Problem") + "Error", embedded.get(uri)
        )
        for uri, model in sorted(problems.items())
    ]


def _merge_models(models: PythonModels, types: OpenApiTypes, shared: set[str]) -> None:
    declarations = {item.name: item.type for item in types.declarations()}
    for declaration in enum_declarations(declarations):
        name = declaration.name
        existing = models.declarations.get(name)
        if existing is None:
            models.declarations[name] = declaration.type
            continue
        enum = isinstance(existing, StringEnum) or isinstance(
            declaration.type, StringEnum
        )
        if name not in shared or (enum and existing != declaration.type):
            raise ClientNameError(f"Python model name collision: {name}")


class _HttpMethod:
    def __init__(
        self,
        endpoint: HttpEndpoint,
        types: OpenApiTypes,
        models: PythonModels,
        *,
        forms: dict[str, dict[str, str] | None],
    ) -> None:
        self._endpoint = endpoint
        self._types = types
        self._models = models
        self._forms = forms
        self._form = ""
        self._imports = {"Mapping", "Timeout", "DEFAULT"}
        self._model_names: set[str] = set()
        self._names = {"self", "headers", "timeout_seconds"}

    def collect_problems(self, problems: dict[str, str]) -> None:
        document = self._types.document
        for raw in self._endpoint.failures:
            for media, entry in resolve_ref(document, raw).get("content", {}).items():
                for uri, payload in self._types.http_problems(
                    media, entry.get("schema", {})
                ):
                    model = self._models.add("HttpProblem", payload)
                    if problems.setdefault(uri, model.name) != model.name:
                        raise UnsupportedContractError(
                            f"Conflicting HTTP problem models for {uri}"
                        )

    def render(self) -> PythonMethod:
        endpoint = self._endpoint
        source = endpoint.source
        hint = schema_name(source)
        path = operation_path(source)
        signature = []
        parameters: dict[str, list[str]] = {"path": [], "query": [], "header": []}
        if endpoint.request:
            self._names.add("body")
        names = [python_identifier(p.name) for p in endpoint.parameters]
        helper = "_parameter" if "parameter" in names else "parameter"
        for p, name in zip(endpoint.parameters, names, strict=True):
            wire = p.name
            if name in self._names:
                raise ClientNameError(f"Reserved or duplicate Python argument: {name}")
            self._names.add(name)
            annotation = self._annotation(p.schema, hint + schema_name(wire))
            default = "" if p.required else " | None = None"
            signature.append(f"{name}: {annotation}{default}")
            value = name
            if self._formatted(p.schema):
                self._imports.add(helper)
                value = f"{helper}({annotation}, {name})"
            parameters[p.location].append(f"{python_string(wire)}: {value}")
        arguments = [python_string(endpoint.path)]
        for location, entries in parameters.items():
            if entries:
                key = "query" if location == "query" else f"{location}_params"
                arguments.append(mapping(f"{key}=", entries))
        if endpoint.request:
            self._body(
                endpoint.request,
                hint,
                signature=signature,
                options=arguments,
            )
        signature.extend(
            [
                "headers: Mapping[str, str] | None = None",
                "timeout_seconds: Timeout = DEFAULT",
            ]
        )
        response = self._response(hint)
        if endpoint.idempotent:
            arguments.append("idempotent=True")
        if response.stream:
            arguments.insert(0, python_string(endpoint.method.upper()))
        arguments.extend(
            [response.options, "headers=headers", "timeout_seconds=timeout_seconds"]
        )
        return PythonMethod(
            source="http:" + source,
            path=tuple(map(python_identifier, path)),
            imports=frozenset(self._imports),
            models=frozenset(self._model_names),
            form=self._form,
            signature=tuple(signature),
            returns=response.annotation,
            verb="stream" if response.stream else endpoint.method,
            arguments=tuple(arguments),
        )

    def _formatted(self, schema: Mapping[str, Any]) -> bool:
        node = resolve_ref(self._types.document, dict(schema))
        if "items" in node:
            return self._formatted(node["items"])
        for key in ("anyOf", "oneOf", "allOf"):
            if key in node:
                return any(self._formatted(part) for part in node[key])
        return node.get("format") in STRING_FORMATS

    def _body(
        self,
        request: HttpRequest,
        hint: str,
        *,
        signature: list[str],
        options: list[str],
    ) -> None:
        if len(request.contents) != 1:
            raise UnsupportedContractError("Python methods need one request media type")
        content = request.contents[0]
        options.append("body=body")
        if content.kind == "binary":
            annotation = "bytes | AsyncIterable[bytes]"
            self._imports.add("AsyncIterable")
        elif content.kind == "text":
            annotation = "str"
        elif content.kind == "multipart":
            schema = resolve_ref(self._types.document, dict(content.schema))
            if not schema.get("properties"):
                raise UnsupportedContractError("Multipart requests need named fields")
            annotation = hint + "Form"
            while annotation in self._forms:
                annotation += "Value"
            self._forms[annotation] = self._form_fields(schema)
            self._form = annotation
        else:
            annotation = self._annotation(content.schema, hint + "Body")
            options.append(f"body_type={self._runtime_type(annotation)}")
        if content.name != "application/json":
            options.append(f"content_type={python_string(content.name)}")
        if not request.required:
            self._imports.update(("Unset", "UNSET"))
        default = "" if request.required else " | Unset = UNSET"
        signature.append(f"body: {annotation}{default}")

    def _form_fields(self, schema: Mapping[str, Any]) -> dict[str, str] | None:
        if schema.get("additionalProperties"):
            return None
        required = schema.get("required", [])
        fields = {}
        for name, value in schema["properties"].items():
            annotation = self._form_type(value)
            if name not in required:
                annotation = f"NotRequired[{annotation} | None]"
            fields[name] = annotation
        return fields

    def _form_type(self, schema: Any, *, repeated: bool = True) -> str:
        types = self._form_types(schema, repeated=repeated)
        return " | ".join(dict.fromkeys(types)) or "FormValue"

    def _form_types(self, schema: Any, *, repeated: bool) -> Iterator[str]:
        node = (
            resolve_ref(self._types.document, schema)
            if isinstance(schema, dict)
            else {}
        )
        kind = node.get("type")
        parts = [{"type": item} for item in kind] if isinstance(kind, list) else []
        for key in ("anyOf", "oneOf", "allOf"):
            parts.extend(node.get(key, []))
        media = node.get("contentMediaType")
        if node.get("format") == "binary" or media == "application/octet-stream":
            yield "FormFile"
        elif parts:
            for part in parts:
                yield from self._form_types(part, repeated=repeated)
        elif kind == "array" and repeated:
            item = self._form_type(node.get("items"), repeated=False)
            yield f"Repeated[{item}]"
        elif kind != "null":
            yield _FORM_TYPES.get(str(kind), "FormValue")
            if node.get("format") in STRING_FORMATS:
                yield STRING_FORMATS[node["format"]]

    def _response(self, hint: str) -> _ResponseShape:  # noqa: C901, PLR0912 -- renders one file from top to bottom
        annotations = []
        cases = []
        downloads = False
        for status, contents in self._endpoint.responses.items():
            if not contents:
                redirect = status.startswith("3") and status != "304"
                if redirect:
                    self._imports.add("Response")
                result = "Response" if redirect else "None"
                annotations.append(result)
                cases.append(f"{status}: {result}")
                continue
            media_types = []
            for content in contents:
                if content.kind == "json":
                    result = self._annotation(content.schema, hint + "Response")
                    annotations.append(result)
                elif content.kind == "text":
                    result = "str"
                    annotations.append(result)
                else:
                    downloads = True
                    result = "bytes"
                decoder = self._runtime_type(result)
                if len(contents) == 1 and content.media == "application/json":
                    cases.append(f"{status}: {decoder}")
                else:
                    media_types.append(f"{python_string(content.media)}: {decoder}")
            if media_types:
                cases.append(mapping(f"{status}: ", media_types, indent=16))
        if downloads:
            if annotations:
                raise UnsupportedContractError(
                    "Streamed downloads need a separate operation from ordinary "
                    "responses"
                )
            self._imports.update(("AbstractAsyncContextManager", "Response"))
            annotations.append("AbstractAsyncContextManager[Response]")
        if not annotations:
            self._imports.add("Never")
        returns = list(dict.fromkeys(annotations))
        if "None" in returns:
            returns.remove("None")
            returns.append("None")
        return _ResponseShape(
            annotation=" | ".join(returns) or "Never",
            stream=downloads,
            options=mapping("responses=", cases),
        )

    def _runtime_type(self, annotation: str) -> str:
        if annotation == "None":
            self._imports.add("NoneType")
            return "NoneType"
        if annotation in self._names:
            self._imports.add("builtins")
            return "_builtins." + annotation
        return annotation

    def _annotation(self, schema: Any, hint: str) -> str:
        value = self._types.parse(schema)
        if isinstance(value, Scalar) and not value.constraints:
            annotation = (
                self._models.render_type(value, hint=hint)
                .removeprefix("_formats.")
                .removeprefix("_uuid.")
            )
            if annotation in (*STRING_FORMATS.values(), "JsonValue"):
                self._imports.add(annotation)
            return annotation
        if not isinstance(value, Reference):
            value = self._models.add(hint, value)
        name = value.name
        if (
            name in _NAMESPACE_IMPORTS
            or name.endswith(("Client", "Session"))
            or not name[0].isupper()
        ):
            self._imports.add("_models")
            return "_models." + name
        self._model_names.add(name)
        return name
