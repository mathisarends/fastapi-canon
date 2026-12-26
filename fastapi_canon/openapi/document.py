from collections.abc import Callable, Mapping
from copy import deepcopy
from typing import Any
from urllib.parse import unquote

from fastapi import FastAPI

from fastapi_canon.errors import ConfigurationError, ErrorConfigurationError

from .brands import export_brands

_OPERATIONS = dict.fromkeys(
    ("get", "put", "post", "delete", "options", "head", "patch", "trace"), "operation"
)
_EXAMPLES = {"example": "", "examples": "{example}"}
_OPENAPI_3_1: Mapping[str, Mapping[str, str]] = {
    "document": {
        "openapi": "",
        "info": "",
        "jsonSchemaDialect": "",
        "security": "",
        "externalDocs": "",
        "servers": "[server]",
        "tags": "[tag]",
        "paths": "{path}",
        "webhooks": "{path}",
        "components": "components",
    },
    "components": {
        "schemas": "",
        "responses": "{response}",
        "parameters": "{parameter}",
        "examples": "{example}",
        "requestBodies": "{body}",
        "headers": "{header}",
        "securitySchemes": "{scheme}",
        "links": "{link}",
        "callbacks": "{callback}",
        "pathItems": "{path}",
    },
    "path": {
        "$ref": "",
        "summary": "",
        "description": "",
        "servers": "[server]",
        "parameters": "[parameter]",
        **_OPERATIONS,
    },
    "operation": {
        "tags": "",
        "summary": "",
        "description": "",
        "externalDocs": "",
        "operationId": "",
        "deprecated": "",
        "security": "",
        "servers": "[server]",
        "parameters": "[parameter]",
        "requestBody": "body",
        "responses": "{response}",
        "callbacks": "{callback}",
    },
    "parameter": {
        "name": "",
        "in": "",
        "description": "",
        "required": "",
        "deprecated": "",
        "allowEmptyValue": "",
        "allowReserved": "",
        "style": "",
        "explode": "",
        "schema": "",
        "content": "{media}",
        **_EXAMPLES,
    },
    "header": {
        "description": "",
        "required": "",
        "deprecated": "",
        "style": "",
        "explode": "",
        "schema": "",
        "content": "{media}",
        **_EXAMPLES,
    },
    "body": {"description": "", "required": "", "content": "{media}"},
    "media": {"schema": "", "encoding": "{encoding}", **_EXAMPLES},
    "encoding": {
        "contentType": "",
        "style": "",
        "explode": "",
        "allowReserved": "",
        "headers": "{header}",
    },
    "response": {
        "description": "",
        "headers": "{header}",
        "content": "{media}",
        "links": "{link}",
    },
    "example": {"summary": "", "description": "", "value": "", "externalValue": ""},
    "link": {
        "operationRef": "",
        "operationId": "",
        "parameters": "",
        "requestBody": "",
        "description": "",
        "server": "server",
    },
    "scheme": {
        "type": "",
        "description": "",
        "name": "",
        "in": "",
        "scheme": "",
        "bearerFormat": "",
        "openIdConnectUrl": "",
        "flows": "flows",
    },
    "flows": {
        "implicit": "",
        "password": "",
        "clientCredentials": "",
        "authorizationCode": "",
    },
    "server": {"url": "", "description": "", "variables": ""},
    "tag": {"name": "", "description": "", "externalDocs": ""},
}
_REFERENCES = frozenset(
    {"response", "parameter", "example", "body", "header", "scheme", "link", "callback"}
)


# smelt: ignore-next[typing/untyped-dict-return] -- public OpenAPI document
def export_openapi(
    app: FastAPI, select: Callable[[dict[str, Any]], None] | None = None
) -> dict[str, Any]:
    _validate_app(app)
    document = deepcopy(app.openapi())
    version = document.get("openapi", "")
    if not version.startswith(("3.1.", "3.2.")):
        raise ConfigurationError(f"Expected OpenAPI 3.1 or 3.2, got {version!r}")
    if select is not None:
        select(document)
    export_brands(app, document)
    if version.startswith("3.1.") and not _fits_openapi_3_1(document, "document"):
        if (
            document.get("jsonSchemaDialect")
            == "https://spec.openapis.org/oas/3.1/dialect/base"
        ):
            document["jsonSchemaDialect"] = (
                "https://spec.openapis.org/oas/3.2/dialect/2026-02-26"
            )
        document["openapi"] = "3.2.0"
    return document


def retain_referenced_schemas(document: dict[str, Any]) -> None:
    components = document.get("components", {})
    schemas = components.pop("schemas", {})
    reachable: dict[str, Any] = {}
    prefix = "#/components/schemas/"
    pending: list[Any] = [document]
    while pending:
        value = pending.pop()
        match value:
            case dict():
                pending.extend(value.values())
            case list():
                pending.extend(value)
            case str() if value.startswith(prefix):
                name = (
                    unquote(value[len(prefix) :].split("/")[0])
                    .replace("~1", "/")
                    .replace("~0", "~")
                )
                if name in schemas and name not in reachable:
                    reachable[name] = schemas[name]
                    pending.append(schemas[name])
    if reachable:
        components["schemas"] = dict(sorted(reachable.items()))
    elif "components" in document and not components:
        del document["components"]


def _fits_openapi_3_1(node: object, shape: str) -> bool:
    if not shape:
        return True
    if shape.startswith("["):
        return isinstance(node, list) and all(
            _fits_openapi_3_1(item, shape[1:-1]) for item in node
        )
    if not isinstance(node, dict):
        return False
    if "$ref" in node and shape in _REFERENCES:
        return True
    if shape == "callback":
        shape = "{path}"
    if shape.startswith("{"):
        return all(_fits_openapi_3_1(item, shape[1:-1]) for item in node.values())
    fields = _OPENAPI_3_1[shape]
    return _fits_fields(node, shape) and all(
        _fits_openapi_3_1(value, fields.get(name, "")) for name, value in node.items()
    )


def _fits_fields(node: dict[str, object], shape: str) -> bool:
    fields = _OPENAPI_3_1[shape]
    if any(name not in fields and not str(name).startswith("x-") for name in node):
        return False
    if shape == "response":
        return "description" in node
    if shape == "parameter":
        if node.get("style") == "cookie":
            return False
        location = node.get("in")
        only_query = {"allowEmptyValue", "allowReserved"} & node.keys()
        return location == "query" or (
            location in ("header", "path", "cookie") and not only_query
        )
    return True


def _validate_app(app: object) -> None:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        msg = "app must be a FastAPI instance"
        raise ErrorConfigurationError(msg)
