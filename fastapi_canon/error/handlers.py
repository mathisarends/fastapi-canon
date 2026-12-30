import logging
from collections.abc import Callable
from typing import cast

from fastapi import FastAPI, Request, WebSocket
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
    websocket_request_validation_exception_handler,
)
from fastapi.exceptions import (
    RequestValidationError,
    ResponseValidationError,
    WebSocketRequestValidationError,
)
from fastapi.utils import is_body_allowed_for_status_code
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.middleware.body_limit import MAX_BODY_SIZE_SCOPE_KEY
from starlette.responses import Response
from starlette.types import ASGIApp, ExceptionHandler, Message, Receive, Scope, Send

from fastapi_canon.errors import ErrorConfigurationError

from .contracts import (
    INSTALLED_HANDLERS_STATE_KEY,
    INSTALLED_REGISTRY_STATE_KEY,
    AnyError,
    ErrorCatalog,
)
from .delivery import (
    builtin_type,
    connection_response,
    http_problem_response,
    internal_error_response,
    problem_response,
)
from .issues import validation_issues
from .openapi import install_openapi
from .rendering import render_problem
from .types import JsonValue

logger = logging.getLogger(__name__)


def install_handlers(  # noqa: C901, PLR0912, PLR0915 -- one nested handler per exception type
    registry: ErrorCatalog,
    app: FastAPI,
    *,
    include_validation_errors: bool,
    include_http_exceptions: bool,
    include_unhandled_errors: bool,
    declares: Callable[[Scope, AnyError], bool] | None = None,
) -> None:
    if not isinstance(app, FastAPI):
        raise ErrorConfigurationError("app must be a FastAPI instance")
    options = (
        include_validation_errors,
        include_http_exceptions,
        include_unhandled_errors,
    )
    for name, value in zip(
        (
            "include_validation_errors",
            "include_http_exceptions",
            "include_unhandled_errors",
        ),
        options,
        strict=True,
    ):
        if not isinstance(value, bool):
            raise ErrorConfigurationError(f"{name} must be a bool")
    installed = getattr(app.state, INSTALLED_REGISTRY_STATE_KEY, None)
    if installed is registry:
        if getattr(app.state, INSTALLED_HANDLERS_STATE_KEY, None) != options:
            raise ErrorConfigurationError(
                "the error catalog is already installed with different "
                "normalization options"
            )
        return
    if installed is not None:
        msg = "a different error catalog is already installed on this application"
        raise ErrorConfigurationError(msg)
    if app.openapi_schema is not None:
        msg = "install the error catalog before generating or caching OpenAPI"
        raise ErrorConfigurationError(msg)
    if app.middleware_stack is not None:
        raise ErrorConfigurationError("install the error catalog before the app starts")

    registry.require_resolved()
    if (
        include_validation_errors or include_unhandled_errors
    ) and registry.type_base is None:
        msg = (
            "type_base is required when validation or unhandled-error normalization "
            "is enabled"
        )
        raise ErrorConfigurationError(msg)

    domain_classes = {
        *(error.error for error in registry.errors),
    }
    for exception_class in domain_classes:
        _ensure_handler_available(app, exception_class)

    if include_http_exceptions:
        _ensure_default_or_available(app, HTTPException, http_exception_handler)
    if include_validation_errors:
        _ensure_default_or_available(
            app, RequestValidationError, request_validation_exception_handler
        )
        _ensure_default_or_available(
            app,
            WebSocketRequestValidationError,
            websocket_request_validation_exception_handler,
        )
        _ensure_handler_available(app, ResponseValidationError)
    if include_unhandled_errors:
        _ensure_handler_available(app, Exception)

    reserved: set[type[Exception]] = set()
    if include_http_exceptions:
        reserved.add(HTTPException)
    if include_validation_errors:
        reserved.update(
            (
                RequestValidationError,
                ResponseValidationError,
                WebSocketRequestValidationError,
            )
        )
    if include_unhandled_errors:
        reserved.add(Exception)
    overlap = domain_classes & reserved
    if overlap:
        exception_names = sorted(exception.__qualname__ for exception in overlap)
        names = ", ".join(exception_names)
        raise ErrorConfigurationError(
            f"domain exceptions conflict with enabled normalization handlers: {names}"
        )
    builtin_codes = set()
    if include_validation_errors:
        builtin_codes.add("validation_error")
    if include_validation_errors or include_unhandled_errors:
        builtin_codes.add("internal_error")
    for error in registry.errors:
        if error.code in builtin_codes:
            raise ErrorConfigurationError(
                f"domain error code {error.code!r} conflicts with enabled normalization"
            )

    install_openapi(
        registry,
        app,
        include_validation_errors=include_validation_errors,
        include_http_exceptions=include_http_exceptions,
        include_internal_error=include_validation_errors or include_unhandled_errors,
    )
    domain_handler = _domain_handler(
        registry, declares, normalize=include_unhandled_errors
    )
    for exception_class in domain_classes:
        app.add_exception_handler(exception_class, domain_handler)
    if include_http_exceptions:
        app.add_exception_handler(
            HTTPException, cast(ExceptionHandler, _http_exception_handler)
        )
        build = app.build_middleware_stack

        def build_with_body_limit_problems() -> ASGIApp:
            return _BodyLimitProblems(build())

        app.build_middleware_stack = build_with_body_limit_problems  # type: ignore[method-assign]  # Wrap FastAPI's lazy stack outside the body limiter.
    if include_validation_errors:
        validation_handler = _request_validation_handler(registry)
        app.add_exception_handler(RequestValidationError, validation_handler)
        app.add_exception_handler(WebSocketRequestValidationError, validation_handler)
        app.add_exception_handler(
            ResponseValidationError, _response_validation_handler(registry)
        )
    elif app.exception_handlers.get(WebSocketRequestValidationError) is cast(
        ExceptionHandler, websocket_request_validation_exception_handler
    ):
        app.add_exception_handler(
            WebSocketRequestValidationError,
            cast(ExceptionHandler, _close_invalid_handshake),
        )
    if include_unhandled_errors:
        app.add_exception_handler(Exception, _unhandled_handler(registry))
    setattr(app.state, INSTALLED_REGISTRY_STATE_KEY, registry)
    setattr(app.state, INSTALLED_HANDLERS_STATE_KEY, options)


class _BodyLimitProblems:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        problem: Response | None = None
        received_bytes = 0

        async def count_body() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
            return message

        async def send_problem(message: Message) -> None:
            nonlocal problem
            if message["type"] == "http.response.start" and message["status"] == 413:
                if _body_exceeds_limit(scope, received_bytes):
                    problem = http_problem_response(
                        Request(scope), HTTPException(413, "Content Too Large")
                    )
                    headers = [
                        (name, value)
                        for name, value in message.get("headers", ())
                        if name
                        not in (b"content-type", b"content-length", b"content-encoding")
                    ]
                    message = {**message, "headers": [*headers, *problem.raw_headers]}
            elif problem is not None and message["type"] == "http.response.body":
                if not message.get("more_body", False):
                    await send({"type": "http.response.body", "body": problem.body})
                return
            await send(message)

        await self.app(scope, count_body, send_problem)


def _body_exceeds_limit(scope: Scope, received_bytes: int) -> bool:
    limit = scope.get(MAX_BODY_SIZE_SCOPE_KEY)
    if not isinstance(limit, int):
        return False
    if received_bytes > limit:
        return True
    try:
        return int(Headers(scope=scope).get("content-length", "0")) > limit
    except ValueError:
        return False


def _domain_handler(
    registry: ErrorCatalog,
    declares: Callable[[Scope, AnyError], bool] | None,
    *,
    normalize: bool,
) -> ExceptionHandler:
    async def handler(
        connection: Request | WebSocket, exception: Exception
    ) -> Response | None:
        error = registry.resolve(exception)
        if error is None:
            raise exception
        if declares is not None and not declares(connection.scope, error):
            if not normalize:
                raise exception
            logger.error(
                "Operation raised registered error %r missing from raises=",
                error.code,
                exc_info=exception,
            )
            return await connection_response(
                connection,
                internal_error_response(registry, connection),
                code="internal_error",
            )
        type_uri = registry.type_uri_for(error)
        if type_uri is None:
            msg = f"error {error.code!r} has no resolved problem type URI"
            raise ErrorConfigurationError(msg)
        try:
            problem, headers = render_problem(error, exception, type_uri=type_uri)
        except Exception:
            logger.exception(
                "Error rendering callback failed",
                extra={
                    "code": error.code,
                    "exception_class": type(exception).__qualname__,
                },
            )
            return await connection_response(
                connection,
                internal_error_response(registry, connection),
                code="internal_error",
            )
        return await connection_response(
            connection,
            problem_response(
                connection, problem.as_dict(), error.status, headers=headers
            ),
            code=error.code,
        )

    return cast(ExceptionHandler, handler)


async def _http_exception_handler(
    request: Request | WebSocket, exception: Exception
) -> Response | None:
    if not isinstance(exception, HTTPException):
        raise exception
    status = exception.status_code
    if not is_body_allowed_for_status_code(status):
        return await connection_response(
            request,
            Response(status_code=status, headers=exception.headers),
            code=f"http_{status}",
        )
    return await connection_response(
        request, http_problem_response(request, exception), code=f"http_{status}"
    )


def _submitted_body(
    exception: RequestValidationError | WebSocketRequestValidationError,
) -> object:
    if not isinstance(exception, RequestValidationError):
        return None
    raised_by_fastapi = exception.endpoint_ctx is not None
    return {} if exception.body is None and raised_by_fastapi else exception.body


def _request_validation_handler(registry: ErrorCatalog) -> ExceptionHandler:
    async def handler(
        request: Request | WebSocket, exception: Exception
    ) -> Response | None:
        if not isinstance(
            exception, RequestValidationError | WebSocketRequestValidationError
        ):
            raise exception
        issues = validation_issues(
            exception.errors(), inputs=_submitted_body(exception)
        )
        payload: dict[str, JsonValue] = {
            "type": builtin_type(registry, "validation_error"),
            "title": "Request validation failed",
            "status": 422,
            "code": "validation_error",
            "issues": [issue.model_dump(mode="json") for issue in issues],
        }
        return await connection_response(
            request, problem_response(request, payload, 422), code="validation_error"
        )

    return cast(ExceptionHandler, handler)


async def _close_invalid_handshake(
    socket: WebSocket, _exception: WebSocketRequestValidationError
) -> None:
    await socket.close(code=1008, reason="validation_error")


def _response_validation_handler(registry: ErrorCatalog) -> ExceptionHandler:
    async def handler(request: Request | WebSocket, exception: Exception) -> Response:
        if not isinstance(exception, ResponseValidationError):
            raise exception
        logger.error(
            "FastAPI response validation failed",
            exc_info=(type(exception), exception, exception.__traceback__),
        )
        return internal_error_response(registry, request)

    return cast(ExceptionHandler, handler)


def _unhandled_handler(registry: ErrorCatalog) -> ExceptionHandler:
    async def handler(request: Request | WebSocket, _exception: Exception) -> Response:
        return internal_error_response(registry, request)

    return cast(ExceptionHandler, handler)


def _ensure_handler_available(app: FastAPI, exception_class: type[Exception]) -> None:
    if exception_class in app.exception_handlers:
        msg = (
            f"application already defines an exception handler for "
            f"{exception_class.__qualname__}"
        )
        raise ErrorConfigurationError(msg)


def _ensure_default_or_available(
    app: FastAPI,
    exception_class: type[Exception],
    known_default: object,
) -> None:
    existing = app.exception_handlers.get(exception_class)
    if existing is not None and existing is not known_default:
        msg = (
            f"application already defines an exception handler for "
            f"{exception_class.__qualname__}"
        )
        raise ErrorConfigurationError(msg)
