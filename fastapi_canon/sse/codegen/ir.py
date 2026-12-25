from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from fastapi_canon.codegen import (
    operation_path,
    schema_name,
    typescript_identifier as identifier,
)
from fastapi_canon.codegen.openapi import (
    Array,
    ContractError,
    Declaration,
    Document,
    EnumAlias,
    LiteralType,
    OpenApiTypes,
    ParameterKey,
    Reference,
    Scalar,
    StringEnum,
    Type,
    Union,
    is_event_stream,
    resolve_ref,
    validate_contract,
)

from .names import slug

if TYPE_CHECKING:
    from fastapi_canon.codegen import ClientLanguage

    from .diagnostics import (
        GenerationDiagnostic,
    )


@dataclass(frozen=True, slots=True)
class Parameter:
    name: str
    argument: str
    location: Literal["path", "query", "header"]
    type: Type
    required: bool
    explode: bool = True


@dataclass(frozen=True, slots=True)
class Body:
    type: Type
    required: bool
    media_type: str = "application/json"


@dataclass(frozen=True, slots=True)
class ErrorResponse:
    status: str
    type: Type
    media_type: str


@dataclass(frozen=True, slots=True)
class SecurityScheme:
    name: str
    kind: str
    location: str | None
    parameter: str | None


@dataclass(frozen=True, slots=True)
class Operation:
    operation_id: str
    name: str
    namespace: tuple[str, ...]
    directory: str
    path: str
    method: str
    parameters: tuple[Parameter, ...]
    body: Body | None
    event: Type
    response_status: str
    errors: tuple[ErrorResponse, ...]
    security: tuple[dict[str, list[str]], ...]
    summary: str = ""
    description: str = ""
    deprecated: bool = False
    canon_stream: bool = False
    problems: tuple[tuple[str, Type], ...] = ()
    http_problems: tuple[tuple[str, Type], ...] = ()


@dataclass(frozen=True, slots=True)
class Contract:
    operations: tuple[Operation, ...]
    declarations: tuple[Declaration, ...]
    security_schemes: tuple[SecurityScheme, ...]

    @property
    def enum_names(self) -> tuple[str, ...]:
        return tuple(
            item.name
            for item in self.declarations
            if isinstance(item.type, StringEnum | EnumAlias)
        )


def build_ir(  # noqa: C901, PLR0912, PLR0915 -- one branch per operation form
    document: Document,
    *,
    target: ClientLanguage = "python",
    diagnostics: list[GenerationDiagnostic] | None = None,
    include_operations: tuple[str, ...] | None = None,
    component_names: dict[str, str] | None = None,
) -> Contract:
    validate_contract(document)
    if include_operations is not None and not _distinct_names(include_operations):
        raise ContractError(
            "include_operations must contain unique nonempty operation IDs"
        )
    types = OpenApiTypes(document)
    operations: list[Operation] = []
    ids: set[str] = set()
    public_names: set[str] = set()
    names: set[tuple[tuple[str, ...], str]] = set()
    namespaces: dict[tuple[str, ...], tuple[str, ...]] = {}
    directories: dict[tuple[str, ...], tuple[str, ...]] = {}
    paths: Document = document.get("paths", {})
    for path, raw_path in sorted(paths.items()):
        path_item = resolve_ref(document, raw_path)
        for method in (
            "get",
            "post",
            "put",
            "patch",
            "delete",
            "options",
            "head",
            "trace",
        ):
            if method not in path_item:
                continue
            raw: Document = path_item[method]
            responses: Document = raw.get("responses", {})
            streams: list[tuple[str, Document]] = []
            errors: list[ErrorResponse] = []
            for status, value in sorted(responses.items()):
                response = resolve_ref(document, value)
                content: Document = response.get("content", {})
                if status.startswith("2"):
                    streams.extend(
                        (status, entry)
                        for name, entry in content.items()
                        if is_event_stream(name)
                    )
            if not streams:
                continue
            operation_id: str = raw.get("operationId", "")
            if not operation_id or operation_id in ids:
                raise ContractError(
                    f"Missing or duplicate streaming operationId: {operation_id!r}"
                )
            ids.add(operation_id)
            if (
                include_operations is not None
                and operation_id not in include_operations
            ):
                continue
            if len(streams) != 1 or method not in {"get", "post"}:
                raise ContractError(
                    f"Expected one GET/POST SSE success response: {method} {path}"
                )
            status, media = streams[0]
            profile = raw.get("x-canon-stream")
            if profile is not None and not isinstance(profile, dict):
                raise ContractError("Invalid Canon event stream profile")
            item_schema = (
                cast(Document, profile).get("businessItemSchema", {})
                if profile is not None
                else media.get("itemSchema", {})
            )
            envelope = resolve_ref(document, item_schema)
            data = resolve_ref(document, envelope.get("properties", {}).get("data", {}))
            if not _requires_data(envelope) or not _carries_json(data):
                raise ContractError(
                    f"SSE data needs application/json contentSchema: {path}"
                )
            public_name = schema_name(operation_id)
            if public_name in public_names:
                raise ContractError(f"Operation identifier collision: {public_name}")
            public_names.add(public_name)
            *parents, member = operation_path(operation_id)
            namespace = tuple(parents)
            keys = tuple(identifier(part) for part in namespace)
            directory = "/".join(slug(part) for part in namespace)
            for depth in range(1, len(namespace) + 1):
                for registry, key in (
                    (namespaces, keys[:depth]),
                    (directories, directory.split("/")[:depth]),
                ):
                    if (
                        registry.setdefault(tuple(key), namespace[:depth])
                        != namespace[:depth]
                    ):
                        raise ContractError(
                            f"Client namespace collision: {'.'.join(namespace[:depth])}"
                        )
            name = identifier(member)
            if (keys, name) in names:
                raise ContractError(
                    f"Operation name collision: {'.'.join((*keys, name))}"
                )
            names.add((keys, name))
            merged: dict[ParameterKey, Document] = {}
            for value in [*path_item.get("parameters", []), *raw.get("parameters", [])]:
                param = resolve_ref(document, value)
                merged[ParameterKey(param["in"], param["name"])] = param
            params: list[Parameter] = []
            arguments: set[str] = set()
            for (location, param_name), param in sorted(merged.items()):
                if location not in {"path", "query", "header"}:
                    raise ContractError(f"Unsupported parameter location: {location}")
                if "content" in param:
                    raise ContractError("Parameters with content are not supported")
                style = "form" if location == "query" else "simple"
                if param.get("style", style) != style or param.get(
                    "allowReserved", False
                ):
                    raise ContractError(
                        f"Unsupported serialization for parameter {param_name}"
                    )
                param_type = types.parse(param.get("schema", {}))
                if not _parameter_type(param_type, types, arrays=location == "query"):
                    supported = "scalar/array" if location == "query" else "scalar"
                    raise ContractError(
                        f"Only {supported} {location} parameters are supported: "
                        f"{param_name}"
                    )
                argument = identifier(param_name)
                if argument in arguments:
                    raise ContractError(f"Parameter name collision: {argument}")
                arguments.add(argument)
                params.append(
                    Parameter(
                        param_name,
                        argument,
                        cast(Any, location),
                        param_type,
                        param.get("required", False),
                        param.get("explode", location == "query"),
                    )
                )
            expected = set(re.findall(r"\{([^{}]+)\}", path))
            actual = {param.name for param in params if param.location == "path"}
            if expected != actual:
                raise ContractError(
                    f"Path placeholders do not match parameters: {path}"
                )
            body: Body | None = None
            if "requestBody" in raw:
                request = resolve_ref(document, raw["requestBody"])
                content = request.get("content", {})
                if method != "post" or set(content) != {"application/json"}:
                    raise ContractError(
                        "Streaming request bodies must be POST application/json"
                    )
                if "body" in arguments:
                    raise ContractError(
                        "Parameter 'body' conflicts with the request body"
                    )
                body = Body(
                    types.parse(content["application/json"].get("schema", {})),
                    request.get("required", False),
                )
            http_problems: dict[str, Type] = {}
            for code, value in sorted(responses.items()):
                if code.startswith("2"):
                    continue
                content = resolve_ref(document, value).get("content", {})
                for media_type, error_media in sorted(content.items()):
                    if "schema" in error_media:
                        errors.append(
                            ErrorResponse(
                                code, types.parse(error_media["schema"]), media_type
                            )
                        )
                        for uri, payload in types.http_problems(
                            media_type, error_media["schema"]
                        ):
                            if http_problems.setdefault(uri, payload) != payload:
                                raise ContractError(
                                    f"Conflicting HTTP problem models for {uri}"
                                )
            problem_bindings: list[tuple[str, Type]] = []
            profile = raw.get("x-canon-stream")
            if profile is not None:
                if (
                    profile.get("version") != 1
                    or profile.get("problemEvent") != "canon.problem"
                    or profile.get("completeEvent") != "canon.complete"
                ):
                    raise ContractError("Unsupported Canon event stream profile")
                for problem in profile.get("problems", []):
                    schema = resolve_ref(document, problem)
                    type_uri = schema.get("properties", {}).get("type", {}).get("const")
                    if not isinstance(type_uri, str):
                        raise ContractError("Canon problems need a constant type URI")
                    problem_bindings.append((type_uri, types.parse(problem)))
            operations.append(
                Operation(
                    operation_id,
                    name,
                    namespace,
                    directory,
                    path,
                    method.upper(),
                    tuple(params),
                    body,
                    types.parse(data["contentSchema"]),
                    status,
                    tuple(errors),
                    tuple(raw.get("security", document.get("security", []))),
                    raw.get("summary", ""),
                    raw.get("description", ""),
                    raw.get("deprecated", False),
                    profile is not None,
                    tuple(problem_bindings),
                    tuple(http_problems.items()),
                )
            )
    for keys, name in names:
        if (*keys, name) in namespaces:
            raise ContractError(
                f"Operation and namespace share a name: {'.'.join((*keys, name))}"
            )
    if include_operations is not None and (missing := set(include_operations) - ids):
        raise ContractError(f"Unknown SSE operation IDs: {', '.join(sorted(missing))}")
    security: Document = document.get("components", {}).get("securitySchemes", {})
    resolved = {
        name: resolve_ref(document, value) for name, value in sorted(security.items())
    }
    schemes = tuple(
        SecurityScheme(name, scheme["type"], scheme.get("in"), scheme.get("name"))
        for name, scheme in resolved.items()
    )
    from .diagnostics import (  # noqa: PLC0415 -- avoid an import cycle
        collect_diagnostics,
        emit_diagnostics,
    )
    from .enums import with_enums  # noqa: PLC0415 -- avoid an import cycle

    contract = with_enums(Contract(tuple(operations), types.declarations(), schemes))
    if component_names is not None:
        component_names.update((ref, name) for name, ref in types.names.items())
    found = collect_diagnostics(document, contract, target)
    if diagnostics is None:
        emit_diagnostics(found)
    else:
        diagnostics.extend(found)
    return contract


def _distinct_names(names: tuple[str, ...]) -> bool:
    return bool(names) and all(names) and len(set(names)) == len(names)


def _requires_data(envelope: Document) -> bool:
    return envelope.get("type") == "object" and "data" in envelope.get("required", [])


def _carries_json(data: Document) -> bool:
    if data.get("type") != "string" or "contentSchema" not in data:
        return False
    return data.get("contentMediaType") == "application/json"


def _parameter_type(
    type_: Type,
    types: OpenApiTypes,
    seen: frozenset[str] = frozenset(),
    *,
    arrays: bool = True,
) -> bool:
    match type_:
        case Scalar(name=name):
            return name not in {"JsonValue", "never"}
        case LiteralType():
            return True
        case Array(item=item):
            return arrays and _parameter_type(item, types, seen, arrays=False)
        case Union(members=members):
            return all(
                _parameter_type(member, types, seen, arrays=arrays)
                for member in members
            )
        case Reference(name=name) if name not in seen:
            return _parameter_type(
                types.parse(types.pending[name]), types, seen | {name}, arrays=arrays
            )
        case _:
            return False
