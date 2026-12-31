from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import cast

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.types import Scope
from starlette.websockets import WebSocketState

from fastapi_canon.errors import ErrorConfigurationError

from .contracts import ErrorCatalog
from .types import JsonValue, http_problem_title

_PROBLEM_OBSERVER_STATE_KEY = "_canon_problem_telemetry"

type ProblemObserver = Callable[[Scope, str, int], None]


def install_problem_observer(app: FastAPI, observer: ProblemObserver) -> None:
    setattr(app.state, _PROBLEM_OBSERVER_STATE_KEY, observer)


def http_problem_response(
    request: Request | WebSocket, exception: HTTPException
) -> Response:
    status = exception.status_code
    payload: dict[str, JsonValue] = {
        "type": "about:blank",
        "title": http_problem_title(status),
        "status": status,
        "code": f"http_{status}",
    }
    if isinstance(exception.detail, str):
        payload["detail"] = exception.detail
    return problem_response(request, payload, status, headers=exception.headers)


def internal_error_response(
    registry: ErrorCatalog, request: Request | WebSocket
) -> Response:
    request.scope["_canon_failure_reported"] = True
    return problem_response(
        request,
        {
            "type": builtin_type(registry, "internal_error"),
            "title": "Internal Server Error",
            "status": 500,
            "code": "internal_error",
        },
        500,
    )


def problem_response(
    request: Request | WebSocket,
    payload: dict[str, JsonValue],
    status: int,
    *,
    headers: Mapping[str, str] | None = None,
) -> Response:
    response = JSONResponse(
        payload,
        status_code=status,
        headers=headers,
        media_type="application/problem+json",
    )
    request.scope["_canon_problem_code"] = str(payload["code"])
    request.scope["_canon_problem_status"] = status
    enrich = cast(
        ProblemObserver | None,
        getattr(request.app.state, _PROBLEM_OBSERVER_STATE_KEY, None),
    )
    if enrich is not None:
        enrich(request.scope, str(payload["code"]), status)
    return response


def builtin_type(registry: ErrorCatalog, code: str) -> str:
    if registry.type_base is None:
        msg = f"type_base is required to render built-in problem {code!r}"
        raise ErrorConfigurationError(msg)
    return f"{registry.type_base}/{code}"


async def connection_response(
    connection: Request | WebSocket, response: Response, *, code: str
) -> Response | None:
    if not isinstance(connection, WebSocket):
        return response
    if connection.application_state == WebSocketState.DISCONNECTED:
        return None
    if (
        connection.application_state == WebSocketState.CONNECTING
        and "websocket.http.response" in connection.scope.get("extensions", {})
    ):
        await connection.send_denial_response(response)
    else:
        await connection.close(code=close_code(response.status_code), reason=code[:123])
    return None


def close_code(status: int) -> int:
    if status in (429, 503):
        return 1013
    return 1011 if status >= 500 else 1008
