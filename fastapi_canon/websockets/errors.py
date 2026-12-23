from __future__ import annotations

import logging
from enum import IntEnum
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, ValidationError

from fastapi_canon.error import (
    AnyError,
    ErrorCatalog,
    ErrorConfigurationError,
    Problem,
)
from fastapi_canon.error.catalog import (
    active_registry,
    problem_for,
    resolved_registry,
)
from fastapi_canon.error.delivery import close_code
from fastapi_canon.errors import CanonError

from .connection import CLOSE_BY_CODE, ConnectionClose
from .constants import LOGGER_NAME

logger: logging.Logger = logging.getLogger(LOGGER_NAME)


class CallErrorCode(IntEnum):
    PARSE_ERROR = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL_ERROR = -32603
    SERVER_ERROR = -32000
    REQUEST_CANCELLED = -32800


class ProtocolDefinitionError(ErrorConfigurationError):
    pass


class RequestMetadataError(CanonError, ValueError):
    pass


class ValidationIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    loc: list[str | int]
    message: str
    type: str


class MethodNotFoundDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str


class InvalidParamsDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issues: list[ValidationIssue]


class CallError(CanonError):
    code: str = "internal_error"
    title: ClassVar[str] = "Internal error"
    numeric_code: ClassVar[CallErrorCode] = CallErrorCode.SERVER_ERROR

    def __init__(
        self, details: BaseModel | None = None, *, message: str | None = None
    ) -> None:
        self.details = details
        self.message = self.title if message is None else message
        super().__init__(self.message)


class CallProblemError(CallError):
    def __init__(self, error: AnyError, problem: Problem) -> None:
        self.problem = problem
        self.code = problem.code
        super().__init__(message=error.title)


class ParseError(CallError):
    code = "parse_error"
    title = "Parse error"
    numeric_code = CallErrorCode.PARSE_ERROR


class InvalidRequestError(CallError):
    code = "invalid_request"
    title = "Invalid request"
    numeric_code = CallErrorCode.INVALID_REQUEST


class MethodNotFoundError(CallError):
    code = "method_not_found"
    title = "Method not found"
    numeric_code = CallErrorCode.METHOD_NOT_FOUND

    def __init__(self, name: str) -> None:
        super().__init__(MethodNotFoundDetails(method=name))
        self.name = name


class InvalidParamsError(CallError):
    code = "invalid_params"
    title = "Invalid params"
    numeric_code = CallErrorCode.INVALID_PARAMS

    def __init__(
        self,
        error: ValidationError | None = None,
        *,
        message: str | None = None,
    ) -> None:
        issues = [] if error is None else _validation_issues(error)
        super().__init__(
            InvalidParamsDetails(issues=issues),
            message=_issue_message(issues) if message is None else message,
        )


class InternalError(CallError):
    numeric_code = CallErrorCode.INTERNAL_ERROR


class RequestTimeoutError(CallError):
    code = "request_timeout"
    title = "Request timeout"


class RequestCancelledError(CallError):
    code = "request_cancelled"
    title = "Request cancelled"
    numeric_code = CallErrorCode.REQUEST_CANCELLED


class ServerShuttingDownError(CallError):
    code = "server_shutting_down"
    title = "Server shutting down"


def operation_error(
    error: Exception,
    operation: str | None,
    *,
    declared: tuple[AnyError, ...],
    registry: ErrorCatalog,
) -> CallError:
    if isinstance(error, CallError):
        return error
    catalog = resolved_registry(registry)
    definition = catalog.resolve(error)
    if definition is None:
        logger.error("WebSocket operation %s failed", operation, exc_info=error)
        return InternalError()
    if definition not in declared:
        logger.error(
            "WebSocket operation %s raised undeclared error %s",
            operation,
            definition.code,
        )
        return InternalError()
    try:
        problem = problem_for(catalog, error)
    except Exception:
        logger.exception(
            "WebSocket error %s failed to render for operation %s",
            definition.code,
            operation,
        )
        return InternalError()
    assert problem is not None
    return CallProblemError(definition, problem)


def declared_close(
    error: Exception, declared: tuple[AnyError, ...]
) -> tuple[ConnectionClose, str] | None:
    catalog = active_registry()
    definition = None if catalog is None else catalog.resolve(error)
    if definition is None or definition not in declared:
        return None
    return CLOSE_BY_CODE[close_code(definition.status)], definition.code


def _issue_message(issues: list[ValidationIssue]) -> str | None:
    if not issues:
        return None
    first = issues[0]
    location = ".".join(str(part) for part in ("params", *first.loc))
    return f"Invalid params at {location}: {first.message}"


def _validation_issues(error: ValidationError) -> list[ValidationIssue]:
    return [
        ValidationIssue(
            loc=list(issue["loc"]), message=issue["msg"], type=issue["type"]
        )
        for issue in error.errors(include_url=False)
    ]
