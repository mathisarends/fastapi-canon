from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import cast

from fastapi import FastAPI

from fastapi_canon.errors import ErrorConfigurationError

from .contracts import (
    INSTALLED_REGISTRY_STATE_KEY,
    AnyError,
    ErrorCatalog,
)
from .problem import Problem
from .registry import ErrorRegistry
from .rendering import render_problem_payload
from .schemas import compile_problem_schema
from .types import ProblemSchema

_current_registry: ContextVar[ErrorCatalog | None] = ContextVar(
    "canon_error_registry", default=None
)


def app_registry(app: FastAPI, fallback: ErrorRegistry | None = None) -> ErrorRegistry:
    registry = installed_catalog(app, fallback)
    if not isinstance(registry, ErrorRegistry):
        raise ErrorConfigurationError("application has no installed ErrorRegistry")
    return registry


def installed_catalog(
    app: object, fallback: ErrorCatalog | None = None
) -> ErrorCatalog | None:
    state = getattr(app, "state", None)
    return cast(
        ErrorCatalog | None, getattr(state, INSTALLED_REGISTRY_STATE_KEY, fallback)
    )


@contextmanager
def registry_scope(registry: ErrorCatalog | None) -> Iterator[None]:
    token = _current_registry.set(registry)
    try:
        yield
    finally:
        _current_registry.reset(token)


def resolved_registry(fallback: ErrorCatalog) -> ErrorCatalog:
    active = active_registry()
    return active if active is not None else fallback


def active_registry() -> ErrorCatalog | None:
    return _current_registry.get()


def problem_for(
    registry: ErrorCatalog,
    exception: Exception,
    *,
    include_status: bool = False,
    instance: str | None = None,
) -> Problem | None:
    if type(include_status) is not bool:
        raise ErrorConfigurationError("include_status must be a bool")
    error = registry.resolve(exception)
    if error is None:
        return None
    type_uri = registry.type_uri_for(error)
    if type_uri is None:
        raise ErrorConfigurationError(
            f"error {error.code!r} has no resolved problem type URI"
        )
    return render_problem_payload(
        error,
        exception,
        type_uri=type_uri,
        include_status=include_status,
        instance=instance,
    )


def problem_schema(
    registry: ErrorCatalog, error: AnyError, *, include_status: bool = False
) -> ProblemSchema:
    if type(include_status) is not bool:
        raise ErrorConfigurationError("include_status must be a bool")
    schema = compile_problem_schema(registry, error, include_status=include_status)
    schema["$id"] = registry.type_uri_for(error)
    return schema


def internal_problem(registry: ErrorCatalog | None) -> Problem:
    base = registry.type_base if registry is not None else None
    return Problem(
        type=f"{base}/internal_server_error"
        if base
        else "urn:fastapi-canon:internal_server_error",
        title="Internal Server Error",
        code="internal_server_error",
    )
