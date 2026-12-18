import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from fastapi_canon.codegen.http_contract import HttpEndpoint, http_endpoints, media_kind
from fastapi_canon.integrations.sse.codegen.ir import OpenApiTypes, Reference, Scalar
from fastapi_canon.integrations.sse.codegen.names import (
    client_path,
    identifier,
    python_identifier,
)
from fastapi_canon.integrations.sse.codegen.openapi import resolve_ref
from fastapi_canon.integrations.sse.codegen.python import STRING_FORMATS, PythonModels


@dataclass(frozen=True, slots=True, kw_only=True)
class PythonMethod:
    source: str
    path: tuple[str, ...]
    binding: str = ""
    session: tuple[str, ...] = ()
    spec: str = ""
    signature: str = ""
    arguments: str = ""
    stream: bool = False


class _ResponseShape(NamedTuple):
    annotation: str
    stream: bool
    options: str


class PythonHttp:
    def __init__(self, document: dict[str, Any], models: PythonModels) -> None:
        self._types = OpenApiTypes(document)
        self._models = models
        shared = set(models.declarations)
        self.problems: dict[str, str] = {}
        self.methods = []
        for endpoint in http_endpoints(document):
            try:
                self.methods.append(self._method(endpoint))
            except ValueError as error:
                raise ValueError(
                    f"{endpoint.method.upper()} {endpoint.path}: {error}"
                ) from error
        for declaration in self._types.declarations():
            name = declaration.name
            if name in models.declarations and name not in shared:
                raise ValueError(f"Python model name collision: {name}")
            models.declarations.setdefault(name, declaration.type)

    def _method(self, endpoint: HttpEndpoint) -> PythonMethod:
        operation = endpoint.operation
        source = operation["operationId"]
        hint = identifier(source, upper=True)
        group, member = client_path(source, operation.get("tags") or ["http"])
        signature = []
        arguments = []
        path_values = {}
        seen = {"self", "headers", "timeout"}
        if endpoint.request:
            seen.add("body")
        for p in endpoint.parameters:
            wire = p["name"]
            name = python_identifier(wire)
            if name in seen:
                raise ValueError(f"Reserved or duplicate Python argument: {name}")
            seen.add(name)
            annotation = self._annotation(
                p["schema"], hint + identifier(wire, upper=True)
            )
            default = "" if p.get("required") else " | None = None"
            signature.append(f"{name}: {annotation}{default}")
            value = name
            if self._formatted(p["schema"]):
                value = f"_http.parameter({annotation}, {name})"
            if p["in"] == "path":
                path_values["{" + wire + "}"] = f"_http.encode_path({value})"
            else:
                arguments.append(f"({p['in']!r}, {wire!r}, {value})")
        path = " + ".join(
            path_values.get(part, repr(part))
            for part in re.split(r"(\{[^{}]+\})", endpoint.path)
            if part
        )
        kwargs = []
        if arguments:
            kwargs.append(f"parameters=({', '.join(arguments)},)")
        options = [repr(endpoint.method.upper())]
        if endpoint.request:
            self._body(endpoint.request, hint, signature=signature, options=options)
            kwargs.append("body=body")
        signature.extend(
            [
                "headers: Mapping[str, str] | None = None",
                "timeout: _http.Timeout = _http.DEFAULT",
            ]
        )
        kwargs.extend(["headers=headers", "timeout=timeout"])
        response = self._response(endpoint, hint)
        options.append(response.options)
        self._errors(operation)
        return PythonMethod(
            source="http:" + source,
            path=tuple(map(python_identifier, (*group, member))),
            signature="(\n        self,\n        *,\n        "
            + ",\n        ".join(signature)
            + f",\n    ) -> {response.annotation}:",
            spec="_http.Operation(" + ", ".join(options) + ")",
            arguments=",\n            ".join([path, *kwargs]),
            stream=response.stream,
        )

    def _formatted(self, schema: dict[str, Any]) -> bool:
        node = resolve_ref(self._types.document, schema)
        if "items" in node:
            return self._formatted(node["items"])
        for key in ("anyOf", "oneOf", "allOf"):
            if key in node:
                return any(self._formatted(part) for part in node[key])
        return node.get("format") in STRING_FORMATS

    def _body(
        self,
        request: Mapping[str, Any],
        hint: str,
        *,
        signature: list[str],
        options: list[str],
    ) -> None:
        content = request.get("content", {})
        if len(content) != 1:
            raise ValueError("Python methods need one request media type")
        media, entry = next(iter(content.items()))
        kind = media_kind(media)
        if "*" in media or entry.get("encoding"):
            raise ValueError(f"Unsupported request media or custom encoding: {media}")
        if kind == "binary":
            annotation = "bytes | AsyncIterable[bytes]"
        elif kind == "text":
            annotation = "str"
        elif kind == "multipart":
            schema = resolve_ref(self._types.document, entry.get("schema", {}))
            if not schema.get("properties"):
                raise ValueError("Multipart requests need named fields")
            annotation = "Mapping[str, _http.FormValue]"
        else:
            annotation = self._annotation(entry.get("schema", {}), hint + "Body")
            options.append(f"encoder=_http.adapter({annotation})")
        default = "" if request.get("required") else " | _http.Unset = _http.UNSET"
        signature.append(f"body: {annotation}{default}")
        options.extend([f"media={media!r}", f"kind={kind!r}"])

    def _response(self, endpoint: HttpEndpoint, hint: str) -> _ResponseShape:
        annotations = []
        cases = []
        downloads = False
        for status, content in endpoint.responses.items():
            if not content:
                redirect = status.startswith("3") and status != "304"
                annotations.append("_http.Response" if redirect else "None")
                cases.append(f"{status}: {'_http.Response' if redirect else 'None'}")
                continue
            media_types = []
            for name, entry in content.items():
                media = name.partition(";")[0].strip().lower()
                kind = media_kind(name)
                if kind == "json":
                    result = self._annotation(
                        entry.get("schema", {}), hint + "Response"
                    )
                    annotations.append(result)
                    media_types.append(f"{media!r}: _http.adapter({result})")
                elif kind == "text":
                    annotations.append("str")
                    media_types.append(f"{media!r}: str")
                else:
                    downloads = True
                    media_types.append(f"{media!r}: bytes")
            if media_types:
                cases.append(f"{status}: {{" + ", ".join(media_types) + "}")
        if downloads:
            if annotations:
                raise ValueError(
                    "Streamed downloads need a separate operation from ordinary responses"
                )
            return _ResponseShape(
                annotation="AbstractAsyncContextManager[_http.Response]",
                stream=True,
                options="responses={" + ", ".join(cases) + "}",
            )
        return _ResponseShape(
            annotation=" | ".join(dict.fromkeys(annotations)) or "Never",
            stream=False,
            options="responses={" + ", ".join(cases) + "}",
        )

    def _errors(self, operation: Mapping[str, Any]) -> None:
        document = self._types.document
        for status, raw in operation["responses"].items():
            if not status.startswith(("4", "5")):
                continue
            for media, entry in resolve_ref(document, raw).get("content", {}).items():
                if (
                    media.partition(";")[0].strip().lower()
                    != "application/problem+json"
                ):
                    continue
                schema = entry.get("schema", {})
                for variant in schema.get("oneOf", schema.get("anyOf", [schema])):
                    shape = resolve_ref(document, variant)
                    uri = shape.get("properties", {}).get("type", {}).get("const")
                    if not isinstance(uri, str):
                        continue
                    model = self._models.add("HttpProblem", self._types.parse(variant))
                    if self.problems.setdefault(uri, model.name) != model.name:
                        raise ValueError(f"Conflicting HTTP problem models for {uri}")

    def _annotation(self, schema: Any, hint: str) -> str:
        value = self._types.parse(schema)
        if isinstance(value, Scalar) and not value.constraints:
            return self._models.render_type(value, hint=hint)
        if not isinstance(value, Reference):
            value = self._models.add(hint, value)
        return "M." + value.name
