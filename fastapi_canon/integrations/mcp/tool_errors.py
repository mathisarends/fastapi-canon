import json
import logging
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Generator,
    Iterator,
    Sequence,
)
from contextlib import aclosing, contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import (
    Parameter,
    isasyncgenfunction,
    isawaitable,
    iscoroutinefunction,
    isgeneratorfunction,
    signature,
)
from logging import ERROR, WARNING
from threading import Event
from typing import Any, get_type_hints

from fastmcp.exceptions import FastMCPError, PromptError, ResourceError, ToolError
from fastmcp.exceptions import ValidationError as ArgumentError
from fastmcp.server.middleware import Middleware, MiddlewareContext
from mcp import MCPError
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from fastapi_canon.diagnostics import McpKind
from fastapi_canon.error import AnyError
from fastapi_canon.error.issues import ValidationIssue, validation_issues
from fastapi_canon.error.rendering import render_problem_payload
from fastapi_canon.error.types import JsonValue, http_problem_title

from .admission import GateInputError

logger = logging.getLogger(__name__)

_ERRORS = "__canon_mcp_errors__"


class DeclaredMcpError(FastMCPError):
    def __init__(self, error: AnyError, payload: dict[str, JsonValue]) -> None:
        super().__init__(
            json.dumps(payload, ensure_ascii=False),
            log_level=ERROR if error.status >= 500 else WARNING,
        )
        self.error = error
        self.payload = payload


class _ToolFailure(DeclaredMcpError, ToolError):
    pass


class _ResourceFailure(DeclaredMcpError, ResourceError):
    pass


class _PromptFailure(DeclaredMcpError, PromptError):
    pass


_DECLARED: dict[McpKind, type[DeclaredMcpError]] = {
    "tool": _ToolFailure,
    "resource": _ResourceFailure,
    "prompt": _PromptFailure,
}
_REJECTED: dict[McpKind, type[FastMCPError]] = {
    "tool": ToolError,
    "resource": ResourceError,
    "prompt": PromptError,
}


def map_errors(
    function: Callable[..., Any],
    errors: Sequence[AnyError],
    *,
    kind: McpKind = "tool",
) -> Callable[..., Any]:
    exceptions = {error.error: error for error in errors}
    wrapper = _wrapper(function, _Translation(kind, exceptions))
    sig = signature(function)
    annotations = {
        name: parameter.annotation
        for name, parameter in sig.parameters.items()
        if parameter.annotation is not Parameter.empty
    }
    if sig.return_annotation is not Parameter.empty:
        annotations["return"] = sig.return_annotation
    hints = get_type_hints(function, include_extras=True)
    annotations = {name: hints.get(name, value) for name, value in annotations.items()}
    wrapper.__dict__[_ERRORS] = tuple(errors)
    wrapper.__name__ = getattr(function, "__name__", type(function).__name__)
    wrapper.__annotations__ = annotations
    parameters = [
        parameter.replace(annotation=annotations.get(name, Parameter.empty))
        for name, parameter in sig.parameters.items()
    ]
    wrapper.__signature__ = sig.replace(  # type: ignore[attr-defined]  # Public inspect signature override.
        parameters=parameters,
        return_annotation=annotations.get("return", Parameter.empty),
    )
    return wrapper


def mapped_errors(handler: object) -> tuple[AnyError, ...]:
    return getattr(handler, _ERRORS, ())


_HANDLER_ENTERED: ContextVar[Event | None] = ContextVar(
    "mcp_handler_entered", default=None
)


class _Translation:
    def __init__(self, kind: McpKind, errors: dict[type[Exception], AnyError]) -> None:
        self._kind = kind
        self._errors = errors

    @contextmanager
    def __call__(self) -> Iterator[None]:
        entered = _HANDLER_ENTERED.get()
        if entered is not None:
            entered.set()
        try:
            yield
        except (FastMCPError, MCPError):
            raise
        except GateInputError as rejected:
            raise _REJECTED[self._kind](
                _rejected_inputs(validation_issues(rejected.errors)), log_level=WARNING
            ) from rejected
        except Exception as exception:
            declared = (self._errors.get(base) for base in type(exception).__mro__)
            error = next((error for error in declared if error is not None), None)
            if (
                error is None
                and isinstance(exception, HTTPException)
                and 400 <= exception.status_code < 500
            ):
                status = exception.status_code
                rejection = {
                    "code": f"http_{status}",
                    "detail": http_problem_title(status),
                }
                raise _REJECTED[self._kind](
                    json.dumps(rejection), log_level=WARNING
                ) from None
            if error is None:
                logger.exception("Undeclared failure in MCP %s", self._kind)
                raise _internal_failure(self._kind) from exception
            try:
                payload = _payload(error, exception)
            except Exception as rendering:
                logger.exception("Failed to render MCP error %s", error.code)
                raise _internal_failure(self._kind) from rendering
            failure = _DECLARED[self._kind]
            raise failure(error, payload) from exception


def _wrapper(
    function: Callable[..., Any], translated: _Translation
) -> Callable[..., Any]:
    if isasyncgenfunction(function):

        @wraps(function)
        async def async_items(*args: Any, **kwargs: Any) -> AsyncGenerator[Any, None]:
            with translated():
                async with aclosing(function(*args, **kwargs)) as results:
                    async for item in results:
                        yield item

        return async_items
    if iscoroutinefunction(function):

        @wraps(function)
        async def coroutine(*args: Any, **kwargs: Any) -> Any:
            with translated():
                return await function(*args, **kwargs)

        return coroutine
    if isgeneratorfunction(function):

        @wraps(function)
        def items(*args: Any, **kwargs: Any) -> Generator[Any, Any, Any]:
            with translated():
                return (yield from function(*args, **kwargs))

        return items

    @wraps(function)
    def call(*args: Any, **kwargs: Any) -> Any:
        with translated():
            result = function(*args, **kwargs)
        return _awaited(result, translated) if isawaitable(result) else result

    return call


async def _awaited(result: Awaitable[Any], translated: _Translation) -> Any:
    with translated():
        return await result


class ArgumentFailures(Middleware):
    async def on_call_tool(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        return await _invoke("tool", context, call_next)

    async def on_read_resource(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        return await _invoke("resource", context, call_next)

    async def on_get_prompt(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        return await _invoke("prompt", context, call_next)


async def _invoke(
    kind: McpKind, context: MiddlewareContext[Any], call_next: Any
) -> Any:
    entered = Event()
    token = _HANDLER_ENTERED.set(entered)
    try:
        return await call_next(context)
    except (ArgumentError, PromptError, ResourceError) as invalid:
        cause = invalid.__cause__
        if entered.is_set() or not (
            isinstance(invalid, ArgumentError)
            or isinstance(cause, ValueError | TypeError)
        ):
            raise
        if isinstance(cause, ValidationError):
            issues = validation_issues(
                cause.errors(
                    include_url=False, include_context=False, include_input=False
                ),
                source="arguments",
                inputs=getattr(context.message, "arguments", None),
            )
        else:
            issues = [
                ValidationIssue(
                    path=["arguments"],
                    code="invalid_value",
                    message="Invalid arguments",
                )
            ]
        raise _REJECTED[kind](_rejected_inputs(issues), log_level=WARNING) from None
    finally:
        _HANDLER_ENTERED.reset(token)


def _internal_failure(kind: McpKind) -> FastMCPError:
    payload = {"code": "internal_error", "detail": "Internal server error"}
    return _REJECTED[kind](json.dumps(payload), log_level=ERROR)


def _rejected_inputs(issues: list[ValidationIssue]) -> str:
    payload = {
        "code": "validation_error",
        "detail": "Request validation failed",
        "issues": [issue.model_dump(mode="json") for issue in issues],
    }
    return json.dumps(payload, ensure_ascii=False)


def _payload(error: AnyError, exception: Exception) -> dict[str, JsonValue]:
    problem = render_problem_payload(
        error,
        exception,
        type_uri=error.type or f"urn:fastapi-canon:{error.code}",
        include_status=False,
    )
    members = problem.as_dict()
    del members["type"]
    title = members.pop("title")
    code = members.pop("code")
    detail = members.pop("detail", title)
    return {"code": code, "detail": detail, **members}
