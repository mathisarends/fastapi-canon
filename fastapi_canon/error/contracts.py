from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any, NamedTuple, Protocol

from fastapi_canon.errors import ErrorConfigurationError

from .error import Error

type AnyError = Error[Any]

DEFAULT_TYPE_BASE = "urn:fastapi-canon:problem"
BODY_LIMIT_EXTENSION = "x-fastapi-canon-body-limit"
ERRORS_EXTENSION = "x-fastapi-canon-errors"
HTTP_STATUSES_EXTENSION = "x-fastapi-canon-http-statuses"
SUCCESS_EXTENSION = "x-fastapi-canon-success"
INSTALLED_REGISTRY_STATE_KEY = "_fastapi_canon_error_registry"
INSTALLED_HANDLERS_STATE_KEY = "_fastapi_canon_error_options"


_HTTP_METHODS = frozenset(
    {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
)


class ErrorCatalog(Protocol):
    """Read-only error catalog consumed by HTTP and OpenAPI adapters."""

    @property
    def errors(self) -> tuple[AnyError, ...]:
        """Registered error definitions in registration order."""

    @property
    def type_base(self) -> str | None:
        """Base URI for problem types without an explicit type URI."""

    def resolve(self, exception: Exception) -> AnyError | None:
        """Use exception MRO order to select the most specific registered definition."""
        ...

    def type_uri_for(self, error: AnyError) -> str | None:
        """Return the problem type URI resolved for a registered error."""

    def contains(self, error: AnyError) -> bool:
        """Report whether this catalog registers the error definition."""

    def require_resolved(self) -> None:
        """Reject installation while any registered problem type URI is unresolved."""
        ...


# smelt: ignore-next[typing/untyped-dict-return] -- OpenAPI operations
def iter_operations(
    document: Mapping[str, Any],
) -> Iterator[tuple[str, dict[str, Any]]]:
    for section in ("paths", "webhooks"):
        for path, item in document.get(section, {}).items():
            if not isinstance(item, dict):
                continue
            for method, operation in item.items():
                if method in _HTTP_METHODS and isinstance(operation, dict):
                    yield f"{method.upper()} {path}", operation


class ResponseContracts(NamedTuple):
    errors: tuple[AnyError, ...]
    http_statuses: tuple[int, ...]
    success: tuple[int, str | None] | None


def errors_by_identity(registry: ErrorCatalog | None) -> Mapping[str, AnyError]:
    if registry is None:
        return {}
    return {str(id(error)): error for error in registry.errors}


def contracts_from_responses(  # noqa: C901, PLR0912 -- one branch per response form
    path: str, responses: Mapping[str, Any], by_identity: Mapping[str, AnyError]
) -> ResponseContracts:
    result: list[AnyError] = []
    seen: set[int] = set()
    http_statuses: list[int] = []
    seen_http_statuses: set[int] = set()
    success: tuple[int, str | None] | None = None

    for configured_status, configured_response in responses.items():
        response: object = configured_response
        if not isinstance(response, Mapping):
            continue
        if ERRORS_EXTENSION in response:
            identities = response[ERRORS_EXTENSION]
            if not isinstance(identities, list) or not all(
                isinstance(identity, str) for identity in identities
            ):
                msg = f"route {path!r} contains invalid fastapi-canon error metadata"
                raise ErrorConfigurationError(msg)
            for identity in identities:
                error = by_identity.get(identity)
                if error is None:
                    raise undeclared_error(path)
                if id(error) not in seen:
                    seen.add(id(error))
                    result.append(error)

        if HTTP_STATUSES_EXTENSION in response:
            statuses = response[HTTP_STATUSES_EXTENSION]
            if not isinstance(statuses, list) or not all(
                isinstance(status, int)
                and not isinstance(status, bool)
                and 400 <= status <= 599
                for status in statuses
            ):
                msg = (
                    f"route {path!r} contains invalid fastapi-canon HTTP "
                    "status metadata"
                )
                raise ErrorConfigurationError(msg)
            for status in statuses:
                if status not in seen_http_statuses:
                    seen_http_statuses.add(status)
                    http_statuses.append(status)

        if SUCCESS_EXTENSION in response:
            media_type = response[SUCCESS_EXTENSION]
            if media_type is not None and not isinstance(media_type, str):
                msg = f"route {path!r} contains invalid fastapi-canon success metadata"
                raise ErrorConfigurationError(msg)
            try:
                status = int(configured_status)
            except (TypeError, ValueError) as error:
                msg = f"route {path!r} has a non-numeric success status"
                raise ErrorConfigurationError(msg) from error
            if success is not None:
                msg = f"route {path!r} declares multiple success contracts"
                raise ErrorConfigurationError(msg)
            success = (status, media_type or None)

    return ResponseContracts(tuple(result), tuple(http_statuses), success)


def undeclared_error(path: str) -> ErrorConfigurationError:
    return ErrorConfigurationError(
        f"route {path!r} declares an error whose exact definition is missing from "
        "the installed catalog. Add its router to a Feature or declare the error "
        "with Feature(raises=[...])."
    )
