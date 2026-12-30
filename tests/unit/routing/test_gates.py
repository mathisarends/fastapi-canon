import inspect
from functools import partial
from typing import Any, Protocol

import pytest
from fastapi import FastAPI, Request, Response, WebSocket

from fastapi_canon import Error, Gate, Router, authenticated, gate
from fastapi_canon.errors import ConfigurationError


@pytest.mark.parametrize("invalid", [False, None, "", [True]])
def test_invalid_requirements_are_not_treated_as_public(invalid: Any) -> None:
    with pytest.raises(ConfigurationError, match="requires"):
        Router(requires=invalid)


def test_a_listed_gate_cannot_follow_a_gate_that_already_runs_it() -> None:
    @gate()
    def member() -> bool:
        return True

    @gate(requires=member)
    def owner() -> bool:
        return True

    @gate()
    def trusted() -> bool:
        return True

    for ordered in ([member, owner], [trusted, owner, trusted], (owner, owner)):
        Router(requires=ordered)
    with pytest.raises(
        ConfigurationError,
        match=r"Gate 'member' already runs before 'owner'\. List it before 'owner'",
    ):
        Router(requires=[trusted, owner, member])
    with pytest.raises(ConfigurationError, match="'member' already runs before"):
        gate(requires=[owner, member])


def test_authentication_and_denial_require_matching_statuses() -> None:
    error = Error(error=ValueError, status=400, code="invalid")
    with pytest.raises(ConfigurationError, match="401"):
        authenticated(denied=error)
    with pytest.raises(ConfigurationError, match="403"):
        gate(denied=error)


def test_authentication_rejects_an_async_expiry_selector() -> None:
    async def expiry(value: object) -> float:
        return 0.0

    error = Error(error=ValueError, status=401, code="invalid")
    with pytest.raises(ConfigurationError, match="expires_at"):
        authenticated(denied=error, expires_at=expiry)  # type: ignore[arg-type]  # Invalid callback under test.


def test_authentication_requires_a_concrete_return_type() -> None:
    def optional() -> str | None:
        return None

    with pytest.raises(ConfigurationError, match="concrete identity"):
        authenticated(denied=Error(error=ValueError, status=401, code="invalid"))(
            optional
        )


class Rule(Protocol):
    name: str


@pytest.mark.parametrize(
    "result", [None, Any, object, str | None, list[str], Rule, inspect.Signature.empty]
)
def test_gate_requires_bool_or_a_concrete_return_type(result: Any) -> None:
    def check() -> Any:
        return True

    if result is inspect.Signature.empty:
        del check.__annotations__["return"]
    else:
        check.__annotations__["return"] = result
    with pytest.raises(ConfigurationError, match="'check' must be annotated"):
        gate()(check)


def test_gate_reads_the_return_type_of_callable_instances_and_partials() -> None:
    class Allowed:
        def __call__(self, allowed: bool) -> bool:
            return allowed

    for check in (Allowed(), partial(Allowed(), allowed=True)):
        assert isinstance(gate()(check), Gate)


def test_gate_with_a_value_rejects_denied() -> None:
    denied = Error(error=ValueError, status=403, code="denied")

    def load() -> str:
        return "value"

    with pytest.raises(ConfigurationError, match="denied= has no effect"):
        gate(denied=denied)(load)


def test_missing_path_input_cannot_be_supplied_by_query() -> None:
    @gate()
    def owner(project_id: int) -> bool:
        return project_id == 7

    @gate(requires=owner)
    def editor() -> bool:
        return True

    router = Router()
    with pytest.raises(ConfigurationError, match="project_id"):
        router.get("/projects/{id}", requires=editor)


def test_gate_cannot_read_the_request_body() -> None:
    @gate()
    def large(payload: dict[str, int]) -> bool:
        return bool(payload)

    with pytest.raises(ConfigurationError, match="cannot bind 'payload'"):
        Router().post("/projects", requires=large)


def test_authentication_raises_rejects_values_that_are_not_errors() -> None:
    error = Error(error=ValueError, status=401, code="invalid")
    with pytest.raises(ConfigurationError, match="raises"):
        authenticated(denied=error, raises=[KeyError])  # type: ignore[list-item]  # Invalid declaration under test.


def test_websocket_cannot_silently_inherit_http_gate() -> None:
    @gate()
    def staff() -> bool:
        return False

    child = Router()

    @child.websocket("/socket")
    async def socket(websocket: WebSocket) -> None:
        await websocket.accept()

    parent = Router(requires=staff)
    with pytest.raises(ConfigurationError, match="cannot inherit Canon gates"):
        parent.include_router(child)


def test_raw_route_cannot_bypass_router_gates() -> None:
    @gate()
    def staff() -> bool:
        return False

    async def raw(request: Request) -> Response:
        return Response()

    router = Router(requires=staff)
    router.add_route("/raw", raw)
    app = FastAPI()
    with pytest.raises(ConfigurationError, match="cannot inherit HTTP gates"):
        app.include_router(router)


def test_denial_errors_must_support_construction_without_arguments() -> None:
    class NoAccess(Exception):
        def __init__(self, *, reason: str) -> None:
            super().__init__(reason)

    with pytest.raises(ConfigurationError, match=r"NoAccess.*without arguments"):
        gate(denied=Error(error=NoAccess, status=403, code="no_access"))
    with pytest.raises(ConfigurationError, match=r"NoAccess.*without arguments"):
        authenticated(denied=Error(error=NoAccess, status=401, code="login_required"))
