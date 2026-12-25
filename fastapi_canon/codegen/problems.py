from collections.abc import Set
from importlib.resources import files

WEBSOCKET_ERRORS = (
    "WebSocketError",
    "WebSocketConnectError",
    "WebSocketConnectionLostError",
    "WebSocketRemoteError",
    "WebSocketRequestTimeoutError",
    "WebSocketResponseValidationError",
    "WebSocketTransportError",
)
DEDICATED_ERRORS = (
    "WebSocketClosedError",
    "WebSocketFailedError",
    "WebSocketRefusedError",
    "WebSocketOpenerError",
)


def python_problem_runtime() -> str:
    return (
        files("fastapi_canon.codegen")
        .joinpath("templates", "problem.py")
        .read_text(encoding="utf-8")
    )


def websocket_errors(flags: Set[str]) -> tuple[str, ...]:
    return (
        *WEBSOCKET_ERRORS,
        *(DEDICATED_ERRORS if flags & {"binary", "sockets"} else ()),
        *(("BinaryStreamTimeoutError",) if "binary" in flags else ()),
    )
