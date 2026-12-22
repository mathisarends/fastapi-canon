import copy
from collections.abc import Mapping
from typing import Any, cast

from pydantic import ValidationError

from fastapi_canon.errors import ErrorConfigurationError

from .contracts import AnyError, ErrorCatalog
from .problem import Problem
from .types import CODE_PATTERN, JsonValue, ProblemSchema

PROBLEM_MEDIA_TYPE = "application/problem+json"


def compile_error_schema(
    registry: ErrorCatalog,
    error: AnyError,
) -> ProblemSchema:
    return cast(
        ProblemSchema,
        rewrite_local_definitions(
            compile_problem_schema(registry, error, include_status=True),
            error.effective_schema_name,
        ),
    )


def compile_problem_schema(
    registry: ErrorCatalog,
    error: AnyError,
    *,
    include_status: bool,
) -> ProblemSchema:
    type_uri = registry.type_uri_for(error)
    if type_uri is None:
        msg = f"error {error.code!r} has no resolved problem type URI"
        raise ErrorConfigurationError(msg)
    schema = problem_schema(
        error.effective_schema_name,
        type_uri=type_uri,
        status=error.status if include_status else None,
        code=error.code,
    )
    properties, required = schema["properties"], schema["required"]
    if error.extensions_model is not None:
        extension_schema = error.extensions_model.model_json_schema(
            mode="serialization", by_alias=True
        )
        extension_properties = extension_schema.get("properties", {})
        properties.update(extension_properties)
        required.extend(extension_schema.get("required", []))
        if "$defs" in extension_schema:
            schema["$defs"] = copy.deepcopy(extension_schema["$defs"])
    elif isinstance(error.extensions, Mapping):
        for name, value in error.extensions.items():
            properties[name] = schema_for_static_value(value)
            required.append(name)

    if error.example is not None:
        example = thaw(error.example)
        _validate_example(error, type_uri, example)
        if not include_status:
            example.pop("status", None)
        schema["examples"] = [example]
    return schema


def http_problem_schema(status: int) -> ProblemSchema:
    return problem_schema(
        http_component_name(status),
        type_uri="about:blank",
        status=status,
        code=f"http_{status}",
    )


def http_component_name(status: int) -> str:
    return f"Http{status}Problem"


def request_validation_schema(registry: ErrorCatalog) -> ProblemSchema:
    if registry.type_base is None:
        msg = "type_base is required for the request validation schema"
        raise ErrorConfigurationError(msg)
    code = "request_validation_error"
    schema = problem_schema(
        "RequestValidationProblem",
        type_uri=f"{registry.type_base}/{code}",
        status=422,
        code=code,
    )
    schema["properties"]["errors"] = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "detail": {"type": "string"},
                "pointer": {"type": "string"},
                "parameter": {"type": "string"},
                "in": {
                    "type": "string",
                    "enum": ["path", "query", "header", "cookie"],
                },
            },
            "required": ["code", "detail"],
            "additionalProperties": False,
        },
    }
    schema["required"].append("errors")
    return schema


def internal_error_schema(registry: ErrorCatalog) -> ProblemSchema:
    code = "internal_server_error"
    return problem_schema(
        "InternalServerProblem",
        type_uri=f"{registry.type_base}/{code}",
        status=500,
        code=code,
    )


def generic_problem_schema() -> ProblemSchema:
    return problem_document(
        "Problem",
        {
            "type": {"type": "string", "format": "uri-reference"},
            "title": {"type": "string"},
            "status": {"type": "integer", "minimum": 100, "maximum": 599},
            "code": {"type": "string", "pattern": CODE_PATTERN.pattern},
        },
    )


def problem_schema(
    name: str, *, type_uri: str, status: int | None, code: str
) -> ProblemSchema:
    members: dict[str, JsonValue] = {
        "type": {"type": "string", "format": "uri-reference", "const": type_uri},
        "title": {"type": "string"},
    }
    if status is not None:
        members["status"] = {"type": "integer", "const": status}
    members["code"] = {"type": "string", "const": code}
    return problem_document(name, members)


def problem_document(name: str, members: dict[str, JsonValue]) -> ProblemSchema:
    return {
        "type": "object",
        "title": name,
        "description": "RFC 9457 Problem Details with a stable application code.",
        "properties": {
            **members,
            "detail": {"type": "string"},
            "instance": {"type": "string", "format": "uri-reference"},
        },
        "required": list(members),
        "additionalProperties": True,
    }


def add_problem_component(
    components: dict[str, Any], name: str, schema: ProblemSchema
) -> None:
    schema = {**schema, "x-canon-problem": True}
    existing = components.get(name)
    if existing is not None and existing != schema:
        msg = f"OpenAPI component {name!r} already exists with another schema"
        raise ErrorConfigurationError(msg)
    components[name] = schema


def rewrite_local_definitions(value: Any, component: str) -> Any:
    match value:
        case dict():
            rewritten: dict[str, Any] = {}
            for key, item in value.items():
                if key == "$ref" and isinstance(item, str):
                    rewritten[key] = item.replace(
                        "#/$defs/", f"#/components/schemas/{component}/$defs/"
                    )
                else:
                    rewritten[key] = rewrite_local_definitions(item, component)
            return rewritten
        case list():
            return [rewrite_local_definitions(item, component) for item in value]
        case _:
            return value


def schema_for_static_value(value: JsonValue) -> dict[str, JsonValue]:
    thawed = thaw(value)
    return {"const": thawed, "type": _json_type(thawed)}


def _json_type(value: object) -> str:
    match value:
        case None:
            return "null"
        case bool():
            return "boolean"
        case int():
            return "integer"
        case float():
            return "number"
        case str():
            return "string"
        case list():
            return "array"
        case _:
            return "object"


def _validate_example(error: AnyError, type_uri: str, example: dict[str, Any]) -> None:
    expected = {
        "type": type_uri,
        "status": error.status,
        "code": error.code,
    }
    for name, value in expected.items():
        if example.get(name) != value:
            msg = f"example for error {error.code!r} has invalid {name!r}"
            raise ErrorConfigurationError(msg)
    if isinstance(error.extensions, Mapping):
        for name, value in error.extensions.items():
            if example.get(name) != thaw(value):
                msg = (
                    f"example for error {error.code!r} has invalid extension "
                    f"member {name!r}"
                )
                raise ErrorConfigurationError(msg)
    try:
        Problem.model_validate(example)
        if error.extensions_model is not None:
            extension_values = {
                name: value
                for name, value in example.items()
                if name not in {"type", "title", "status", "code", "detail", "instance"}
            }
            error.extensions_model.model_validate(extension_values)
    except ValidationError as validation_error:
        msg = f"example for error {error.code!r} has invalid extension members"
        raise ErrorConfigurationError(msg) from validation_error


def thaw(value: Any) -> Any:
    match value:
        case Mapping():
            return {key: thaw(item) for key, item in value.items()}
        case tuple():
            return [thaw(item) for item in value]
        case _:
            return value
