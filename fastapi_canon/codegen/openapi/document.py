import json
import re
from collections.abc import Iterator, Sequence
from copy import deepcopy
from importlib.resources import files
from typing import Any, NamedTuple, cast
from urllib.parse import unquote

from fastapi import FastAPI
from pydantic import JsonValue
from pydantic_core import SchemaError as PatternError, SchemaValidator, core_schema

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.openapi import export_openapi

type Document = dict[str, Any]

_DIALECTS = {
    "3.1": "https://spec.openapis.org/oas/3.1/dialect/base",
    "3.2": "https://spec.openapis.org/oas/3.2/dialect/2026-02-26",
}


class ContractError(ConfigurationError):
    pass


class ParameterKey(NamedTuple):
    location: str
    name: str


class HttpProblemSchema(NamedTuple):
    uri: str
    schema: dict[str, JsonValue]


def http_problem_schemas(
    document: Document,
    media_type: str,
    schema: Document | bool,  # noqa: FBT001 -- JSON Schema allows boolean schemas
) -> Iterator[HttpProblemSchema]:
    media = media_type.partition(";")[0].strip().lower()
    if media != "application/problem+json" or isinstance(schema, bool):
        return
    root = resolve_ref(document, schema)
    for variant in root.get("oneOf") or root.get("anyOf") or [schema]:
        if isinstance(variant, bool):
            continue
        uri = problem_uri(resolve_ref(document, variant))
        if uri is not None:
            yield HttpProblemSchema(uri, variant)


def is_event_stream(media_type: str) -> bool:
    return media_type.partition(";")[0].strip().lower() == "text/event-stream"


# smelt: ignore-next[typing/untyped-dict-return] -- any OpenAPI object
def resolve_ref(document: Document, value: Document) -> Document:
    seen: set[str] = set()
    while "$ref" in value:
        ref: str = value["$ref"]
        if ref in seen:
            raise ContractError(f"Cyclic reference: {ref}")
        seen.add(ref)
        target = resolve_pointer(document, ref)
        if not isinstance(target, dict):
            raise ContractError(f"Reference does not point to an object: {ref}")
        value = {**target, **{k: v for k, v in value.items() if k != "$ref"}}
    return value


def problem_uri(schema: Document) -> str | None:
    match schema.get("properties"):
        case {"type": {"const": "about:blank"}, "code": {"const": str(code)}}:
            return f"about:blank#{code}"
        case {"type": {"const": str(uri)}} if uri != "about:blank":
            return uri
        case _:
            return None


def resolve_pointer(document: Document, ref: str) -> Any:
    if not ref.startswith("#/"):
        raise ContractError(f"Only local OpenAPI references are supported: {ref!r}")
    target: Any = document
    try:
        for part in unquote(ref[2:]).split("/"):
            key = part.replace("~1", "/").replace("~0", "~")
            target = target[int(key) if isinstance(target, list) else key]
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        raise ContractError(f"Unresolved reference: {ref}") from exc
    return target


# smelt: ignore-next[typing/untyped-dict-return] -- public OpenAPI document
def export_schema(app: FastAPI) -> Document:
    try:
        document = export_openapi(app)
    except ValueError as exc:
        raise ContractError(str(exc)) from exc
    validate_contract(document)
    return document


def validate_contract(document: Document) -> None:  # noqa: C901 -- one branch per schema form
    try:
        from jsonschema import Draft4Validator, Draft202012Validator
        from jsonschema.exceptions import SchemaError
    except ImportError as exc:
        raise ContractError(
            "Install fastapi-canon[codegen] to validate contracts"
        ) from exc

    version = ".".join(str(document.get("openapi", "")).split(".")[:2])
    if version not in {"3.0", "3.1", "3.2"}:
        raise ContractError(
            f"Unsupported OpenAPI version {version!r}. Expected OpenAPI 3.0, 3.1 or 3.2"
        )
    validator = Draft4Validator if version == "3.0" else Draft202012Validator
    formats = deepcopy(validator.FORMAT_CHECKER)
    formats.checks("regex", raises=ContractError)(_is_regex)
    meta = json.loads(
        files(__package__).joinpath(f"schemas/openapi-{version}.json").read_text()
    )
    errors = sorted(
        validator(meta).iter_errors(document),  # pyright: ignore[reportUnknownMemberType]  # jsonschema exposes an untyped validator factory.
        key=lambda e: str(e.json_path),
    )
    if errors:
        error = errors[0]
        raise ContractError(
            f"Invalid OpenAPI {version} at {error.json_path}: {error.message}"
        )
    dialect = document.get("jsonSchemaDialect", "")
    if dialect and dialect not in {
        _DIALECTS.get(version),
        "https://json-schema.org/draft/2020-12/schema",
    }:
        raise ContractError(f"Unsupported JSON Schema dialect: {dialect}")

    def walk_schema(node: Any, path: str) -> None:
        try:
            validator.check_schema(node, format_checker=formats)
        except SchemaError as exc:
            raise ContractError(
                f"Invalid JSON Schema at {path}: {exc.message}"
            ) from exc
        if not isinstance(node, dict):
            return
        schema = cast(Document, node)
        if "$ref" in schema:
            resolve_pointer(document, schema["$ref"])
        for keyword in ("$defs", "properties", "patternProperties", "dependentSchemas"):
            for name, child in schema.get(keyword, {}).items():
                walk_schema(child, f"{path}/{keyword}/{name}")
        for keyword in ("allOf", "anyOf", "oneOf", "prefixItems"):
            for index, child in enumerate(schema.get(keyword, [])):
                walk_schema(child, f"{path}/{keyword}/{index}")
        for keyword in (
            "items",
            "additionalProperties",
            "unevaluatedProperties",
            "unevaluatedItems",
            "contains",
            "not",
            "if",
            "then",
            "else",
            "propertyNames",
            "contentSchema",
        ):
            if keyword in schema:
                walk_schema(schema[keyword], f"{path}/{keyword}")

    def walk(node: Any, path: str) -> None:
        match node:
            case dict():
                if "$ref" in node:
                    resolve_ref(document, cast(Document, node))
                for key, value in cast(Document, node).items():
                    if key in {"example", "examples", "default", "enum", "const"}:
                        continue
                    if path == "$/components/schemas" or key in {
                        "schema",
                        "itemSchema",
                    }:
                        walk_schema(value, f"{path}/{key}")
                    else:
                        walk(value, f"{path}/{key}")
            case list():
                for index, value in enumerate(cast(Sequence[Any], node)):
                    walk(value, f"{path}/{index}")
            case _:
                pass

    walk(document, "$")


def requires_python_regex(pattern: str) -> bool:
    try:
        SchemaValidator(core_schema.str_schema(pattern=pattern))
    except PatternError:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ContractError(f"Unsupported string pattern: {exc}") from exc
        return True
    return False


def _is_regex(value: object) -> bool:
    if isinstance(value, str):
        requires_python_regex(value)
    return True
