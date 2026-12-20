import pytest
from fastapi import APIRouter, FastAPI

from fastapi_canon import (
    Composition,
    Error,
    ErrorOptions,
    Feature,
)
from fastapi_canon.error import ErrorConfigurationError, ErrorRegistry
from fastapi_canon.openapi import validate_openapi_contracts


class DeclaredError(Exception):
    pass


class InstalledError(Exception):
    pass


def test_validate_openapi_contracts_runs_installed_contract_checks() -> None:
    declared = Error(
        error=DeclaredError,
        status=404,
        code="declared_error",
        title="Declared error",
    )
    installed = Error(
        error=InstalledError,
        status=409,
        code="installed_error",
        title="Installed error",
    )
    declared_registry = ErrorRegistry(errors=[declared])
    router = APIRouter()
    router.get("/resource", responses=declared_registry.responses(declared))(
        lambda: None
    )
    app = FastAPI()
    app.include_router(router)
    installed_registry = ErrorRegistry(
        errors=[installed],
        type_base="https://example.test/problems",
    )
    installed_registry.install(app)

    with pytest.raises(
        ErrorConfigurationError,
        match="exact definition is missing",
    ):
        validate_openapi_contracts(app)


def test_composition_build_validates_its_application() -> None:
    composition = Composition(
        features=(Feature(name="health"),),
        errors=ErrorOptions(type_base="https://example.test/problems"),
    )

    app = composition.build(FastAPI())

    assert app.openapi_schema is not None
