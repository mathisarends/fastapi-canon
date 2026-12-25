from collections.abc import Set
from importlib.resources import files

from .generators import ClientLanguage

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


def problem_runtime(language: ClientLanguage) -> str:
    name = "problem.py" if language == "python" else "problem.ts"
    return (
        files("fastapi_canon.codegen")
        .joinpath("templates", name)
        .read_text(encoding="utf-8")
    )


def websocket_errors(flags: Set[str]) -> tuple[str, ...]:
    return (
        *WEBSOCKET_ERRORS,
        *(DEDICATED_ERRORS if flags & {"binary", "sockets"} else ()),
        *(("BinaryStreamTimeoutError",) if "binary" in flags else ()),
    )
