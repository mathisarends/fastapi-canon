from copy import deepcopy
from typing import Any

from fastapi import FastAPI

from .error import ErrorConfigurationError
from .error.openapi import install_openapi
from .errors import ConfigurationError


# smelt: ignore-next[typing/untyped-dict-return] -- public OpenAPI document
def export_openapi(app: FastAPI) -> dict[str, Any]:
    _validate_app(app)
    document = deepcopy(app.openapi())
    version = document.get("openapi", "")
    if not version.startswith(("3.1.", "3.2.")):
        raise ConfigurationError(f"Expected OpenAPI 3.1 or 3.2, got {version!r}")
    if (
        document.get("jsonSchemaDialect")
        == "https://spec.openapis.org/oas/3.1/dialect/base"
    ):
        document["jsonSchemaDialect"] = (
            "https://spec.openapis.org/oas/3.2/dialect/2026-02-26"
        )
    document["openapi"] = "3.2.0"
    return document


def install_openapi_contracts(app: FastAPI) -> None:
    _validate_app(app)
    if app.openapi_schema is not None:
        msg = "install OpenAPI contracts before generating or caching OpenAPI"
        raise ErrorConfigurationError(msg)
    install_openapi(
        None,
        app,
        include_validation_error=False,
        include_http_exceptions=False,
    )


def validate_openapi_contracts(app: FastAPI) -> None:
    _validate_app(app)
    app.openapi()


def _validate_app(app: object) -> None:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        msg = "app must be a FastAPI instance"
        raise ErrorConfigurationError(msg)
