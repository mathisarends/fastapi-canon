from typing import Any, Self

from pydantic import ValidationError

from automation_client.transport.problem import (
    ApiError,
    ProblemError,
    ProtocolError,
    TransportError,
    close_error_code,
    parse_problem,
)


class WebSocketError(ApiError):
    code = "websocket_error"


class WebSocketRemoteError(WebSocketError):
    def __init__(
        self,
        numeric_code: int,
        code: str,
        message: str,
        details: Any = None,
    ) -> None:
        super().__init__(
            message,
            code=code or "remote_error",
            issues=details.get("issues") if isinstance(details, dict) else None,
        )
        self.numeric_code = numeric_code
        self.details = details


class WebSocketTransportError(TransportError, WebSocketError):
    code = "websocket_transport_error"


class WebSocketRequestTimeoutError(WebSocketTransportError):
    code = "request_timeout"

    def __init__(self, method: str, timeout_seconds: float | None) -> None:
        super().__init__(
            f"WebSocket request {method!r} timed out after "
            f"{timeout_seconds}s (request timeout)"
        )
        self.method = method
        self.timeout_seconds = timeout_seconds


class WebSocketConnectionLostError(WebSocketTransportError):
    def __init__(
        self, *, sent: bool, close_code: int | None = None, reason: str = ""
    ) -> None:
        super().__init__(
            f"WebSocket connection lost ({close_code}): {reason}",
            code=close_error_code(reason, "connection_lost"),
        )
        self.sent = sent
        self.close_code = close_code
        self.reason = reason

    @classmethod
    def from_exception(
        cls, error: BaseException | None, *, sent: bool, socket: Any = None
    ) -> Self:
        code, reason = _close_info(error, socket)
        failure = cls(sent=sent, close_code=code, reason=reason)
        failure.__cause__ = (
            error.__cause__
            if isinstance(error, cls) and error.__cause__ is not None
            else error
        )
        return failure


class WebSocketConnectError(WebSocketTransportError):
    def __init__(
        self,
        message: str,
        *,
        permanent: bool = False,
        status: int | None = None,
        close_code: int | None = None,
        reason: str = "",
    ) -> None:
        super().__init__(
            message, status=status, code=close_error_code(reason, "connect_error")
        )
        self.permanent = permanent
        self.reason = reason
        self.close_code = close_code

    @classmethod
    def from_exception(cls, error: Exception) -> Self:
        response = getattr(error, "response", None)
        status = getattr(response, "status_code", None)
        if status is None:
            status = getattr(error, "status_code", None)
        status = (
            status if isinstance(status, int) and not isinstance(status, bool) else None
        )
        code, reason = _close_info(error)
        failure = cls(
            "Could not open the WebSocket connection",
            permanent=status in (401, 403, 404) or code == 1008,
            status=status,
            close_code=code,
            reason=reason,
        )
        failure.__cause__ = error
        return failure


def _close_info(
    error: BaseException | None, socket: Any = None
) -> tuple[int | None, str]:
    received = getattr(error, "rcvd", None)
    code = getattr(received, "code", None)
    if code is None:
        code = getattr(error, "raw_close_code", None)
    if code is None:
        code = getattr(error, "close_code", getattr(error, "code", None))
    if not isinstance(code, int) or isinstance(code, bool):
        code = getattr(socket, "close_code", None)
    code = code if isinstance(code, int) and not isinstance(code, bool) else None
    reason = getattr(received, "reason", None)
    if reason is None:
        reason = getattr(error, "reason", None)
    if reason is None:
        reason = getattr(socket, "close_reason", None)
    if reason is None:
        reason = "The WebSocket transport is closed"
    return code, str(reason)


class WebSocketOpenerError(WebSocketError):
    code = "websocket_opener_error"


class WebSocketClosedError(WebSocketError):
    code = "websocket_closed"


class WebSocketFailedError(WebSocketError):
    """Raised when the server closed a binary stream or socket with an error code."""

    code = "websocket_failed"

    def __init__(self, close_code: int, reason: str = "") -> None:
        super().__init__(
            f"The WebSocket closed with code {close_code}"
            + (f": {reason}" if reason else ""),
            code=close_error_code(reason, self.code),
        )
        self.close_code = close_code
        self.reason = reason


class WebSocketRefusedError(WebSocketFailedError):
    code = "websocket_refused"


class BinaryStreamTimeoutError(WebSocketTransportError, TimeoutError):
    code = "binary_stream_timeout"

    def __init__(self, timeout_seconds: float) -> None:
        super().__init__(
            f"The server did not close the binary stream within {timeout_seconds}s"
        )
        self.timeout_seconds = timeout_seconds


class WebSocketResponseValidationError(ProtocolError, WebSocketError):
    code = "response_validation_error"

    def __init__(self, method: str, error: ValidationError) -> None:
        super().__init__(f"Invalid response for WebSocket method {method!r}: {error}")
        self.method = method
        self.validation_error = error


class WebSocketStreamValidationError(ProtocolError, WebSocketError):
    code = "stream_validation_error"

    def __init__(self, method: str, error: ValidationError) -> None:
        super().__init__(
            f"Invalid stream message for WebSocket method {method!r}: {error}"
        )
        self.method = method
        self.validation_error = error


def remote_error(
    numeric_code: int, code: str, message: str, details: Any = None, problem: Any = None
) -> WebSocketRemoteError | ProblemError[Any]:
    if problem is not None:
        try:
            return ProblemError(
                parse_problem(problem, embedded=True), numeric_code=numeric_code
            )
        except ValidationError as exc:
            raise ProtocolError("Invalid WebSocket problem") from exc
    return WebSocketRemoteError(numeric_code, code, message, details)
