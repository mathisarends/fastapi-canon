from collections.abc import Set
from importlib.resources import files

from .generators import ClientLanguage
from .templating import template_environment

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


def problem_runtime(language: ClientLanguage, *, app_sdk: bool = False) -> str:
    if language == "typescript":
        env = template_environment("fastapi_canon.codegen", trim_blocks=True)
        return env.get_template("problem.ts.j2").render(app_sdk=app_sdk)
    name = "problem.py"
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
