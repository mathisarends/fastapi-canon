from typing import Any

import pytest
from fastapi import FastAPI, Request, Response, WebSocket

from fastapi_canon import APIRouter, Error, authenticated, gate
from fastapi_canon.errors import ConfigurationError


@pytest.mark.parametrize("invalid", [False, None, "", [True]])
def test_invalid_requirements_are_not_treated_as_public(invalid: Any) -> None:
    with pytest.raises(ConfigurationError, match="requires"):
        APIRouter(requires=invalid)


def test_authentication_and_denial_require_matching_statuses() -> None:
    error = Error(ValueError, status=400, code="invalid")
    with pytest.raises(ConfigurationError, match="401"):
        authenticated(str, error=error)
    with pytest.raises(ConfigurationError, match="403"):
        gate(denied=error)


def test_permission_needs_an_extractor_and_a_nonempty_value() -> None:
    login = Error(ValueError, status=401, code="login_required")
    signed_in = authenticated(str, error=login)
    with pytest.raises(ConfigurationError, match="permissions="):
        signed_in.permission("read")
    reader = authenticated(str, error=login, permissions=lambda account: [account])
    with pytest.raises(ConfigurationError, match="nonempty"):
        reader.permission(" ")


def test_missing_path_input_cannot_be_supplied_by_query() -> None:
    @gate
    def owner(project_id: int) -> bool:
        return project_id == 7

    @gate(requires=owner)
    def editor() -> bool:
        return True

    router = APIRouter()
    with pytest.raises(ConfigurationError, match="project_id"):
        router.get("/projects/{id}", requires=editor)


def test_websocket_cannot_silently_inherit_http_gate() -> None:
    @gate
    def staff() -> bool:
        return False

    child = APIRouter()

    @child.websocket("/socket")
    async def socket(websocket: WebSocket) -> None:
        await websocket.accept()

    parent = APIRouter(requires=staff)
    with pytest.raises(ConfigurationError, match="websocket_policy"):
        parent.include_router(child)


def test_raw_route_cannot_bypass_router_gates() -> None:
    @gate
    def staff() -> bool:
        return False

    async def raw(request: Request) -> Response:
        return Response()

    router = APIRouter(requires=staff)
    router.add_route("/raw", raw)
    app = FastAPI()
    with pytest.raises(ConfigurationError, match="cannot inherit HTTP gates"):
        app.include_router(router)
