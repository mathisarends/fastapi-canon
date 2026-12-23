from collections.abc import Callable
from copy import deepcopy
from typing import Any

from fastapi import FastAPI

from .error import ErrorConfigurationError
from .errors import ConfigurationError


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
    if version.startswith("3.1.") and _declares_item_schema(document):
        if (
            document.get("jsonSchemaDialect")
            == "https://spec.openapis.org/oas/3.1/dialect/base"
        ):
            document["jsonSchemaDialect"] = (
                "https://spec.openapis.org/oas/3.2/dialect/2026-02-26"
            )
        document["openapi"] = "3.2.0"
    return document


def _declares_item_schema(node: object) -> bool:
    match node:
        case dict():
            content = node.get("content")
            if isinstance(content, dict) and any(
                isinstance(media, dict) and "itemSchema" in media
                for media in content.values()
            ):
                return True
            return any(_declares_item_schema(value) for value in node.values())
        case list():
            return any(_declares_item_schema(value) for value in node)
        case _:
            return False


def _validate_app(app: object) -> None:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        msg = "app must be a FastAPI instance"
        raise ErrorConfigurationError(msg)
