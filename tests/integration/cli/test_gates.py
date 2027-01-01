import json
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from textwrap import dedent
from typing import Any, cast

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier

from fastapi_canon import (
    Application,
    Error,
    Feature,
    Router,
    authenticated,
    inspect_app,
    public,
)
from fastapi_canon.checks import GatePolicy
from fastapi_canon.cli.gates import check_gates, served_operations
from fastapi_canon.diagnostics import CheckIssue, CheckReport
from fastapi_canon.integrations.mcp import Mcp, McpMount
from fastapi_canon.integrations.webrtc import Peer, WebRTC

_ROOT = Path(__file__).resolve().parents[3]


class LoginRequired(Exception):
    pass


class User:
    pass


@authenticated(denied=Error(error=LoginRequired, status=401, code="login_required"))
async def signed_in() -> User:
    return User()


def every_transport(namespace: str) -> Router:
    router = Router(namespace=namespace, prefix=f"/{namespace}")

    @router.get("/http")
    async def http() -> str:
        return "ok"

    @router.sse.get("/sse")
    async def sse() -> AsyncIterator[int]:
        yield 1

    @router.ws.method()
    async def method() -> str:
        return "ok"

    @router.ws.stream()
    async def updates() -> AsyncIterator[int]:
        yield 1

    @router.socket("/socket")
    async def socket(message: str) -> str:
        return message

    @router.stream("/stream")
    async def stream() -> AsyncIterator[bytes]:
        yield b"ok"

    @router.webrtc("/webrtc")
    async def webrtc() -> AsyncIterator[Peer]:
        yield cast(Peer, None)

    return router


def served_paths(namespace: str) -> dict[str, str]:
    return {
        f"{namespace}.http": f"GET /{namespace}/http",
        f"{namespace}.sse": f"GET /{namespace}/sse",
        f"{namespace}.method": "WEBSOCKET /ws",
        f"{namespace}.updates": "WEBSOCKET /ws",
        f"{namespace}.socket": f"WEBSOCKET /{namespace}/socket",
        f"{namespace}.stream": f"WEBSOCKET /{namespace}/stream",
        f"{namespace}.webrtc": f"WEBSOCKET /{namespace}/webrtc",
    }


def check(
    app: FastAPI, operations: tuple[str, ...] = (), mcp: tuple[str, ...] = ()
) -> CheckReport:
    policy = GatePolicy(public_operations=operations, public_mcp_operations=mcp)
    return check_gates([tuple(served_operations(app, root=_ROOT))], policy)


def codes(report: CheckReport) -> list[str]:
    return [issue.code for issue in report.issues]


@pytest.mark.parametrize("gated", ["root", "router"])
def test_inherited_gates_protect_operations_on_every_transport(gated: str) -> None:
    requires = [signed_in]
    parent = Router(
        requires=requires if gated == "router" else [],
        include=[every_transport("rooms")],
    )
    app = Application(
        features=[Feature(name="rooms", routers=[parent])],
        router_factory=lambda: Router(requires=requires if gated == "root" else []),
        integrations=[WebRTC()],
    ).build()

    [feature] = inspect_app(app).features
    gates = {
        operation.operation_id: operation.gates
        for operation in (*feature.operations, *feature.websocket_operations)
    }

    assert gates == dict.fromkeys(served_paths("rooms"), ("signed_in",))
    assert check(app).issues == ()


def test_reports_open_operations_on_every_transport() -> None:
    app = Application(
        features=[Feature(name="rooms", routers=[every_transport("rooms")])],
        integrations=[WebRTC()],
    ).build()

    report = check(app)

    assert {issue.message for issue in report.issues} == {
        f"Operation {name!r} ({path}) has no gate"
        for name, path in served_paths("rooms").items()
    }
    assert set(codes(report)) == {"canon.composition.E003"}
    assert {issue.feature_names for issue in report.issues} == {("rooms",)}
    assert check(app, tuple(served_paths("rooms"))).issues == ()


def test_reports_operations_added_on_the_app_with_their_source() -> None:
    async def legacy() -> str:
        return "ok"

    async def raw(socket: WebSocket) -> None:
        await socket.close()

    app = Application(features=[Feature(name="rooms")]).build()
    app.get("/legacy", operation_id="legacy", include_in_schema=False)(legacy)
    app.add_api_websocket_route("/raw", raw)

    report = check(app)

    def source(handler: Any) -> tuple[str]:
        line = handler.__code__.co_firstlineno
        return (f"tests/integration/cli/test_gates.py:{line}",)

    hint = "Add requires= to the operation or its router, or list {} under {}."
    assert report.issues == (
        CheckIssue(
            "canon.composition.E003",
            "Operation 'legacy' (GET /legacy) has no gate",
            hint.format("'legacy'", "public-operations"),
            feature_names=("<application>",),
            locations=source(legacy),
        ),
        CheckIssue(
            "canon.composition.E003",
            "Operation 'raw' (WEBSOCKET /raw) has no gate",
            hint.format("'raw'", "public-operations"),
            feature_names=("<application>",),
            locations=source(raw),
        ),
    )


def test_reports_stale_public_operations() -> None:
    router = Router(namespace="auth")
    router.get("/login", operation_id="auth.login")(list)
    router.get("/me", operation_id="auth.me", requires=signed_in)(list)
    app = Application(features=[Feature(name="auth", routers=[router])]).build()

    report = check(app, ("auth.login", "auth.me", "auth.logout"))

    assert codes(report) == ["canon.composition.E004"] * 2
    assert [issue.message for issue in report.issues] == [
        "public-operations lists 'auth.me', but Operation 'auth.me' (GET /me) "
        "is protected",
        "public-operations lists 'auth.logout', which is not installed",
    ]


def test_one_entry_cannot_open_two_operations() -> None:
    router = Router(namespace="chat")
    router.get("/chat", operation_id="chat.read")(list)

    @router.ws.method()
    async def read() -> str:
        return "ok"

    app = Application(features=[Feature(name="chat", routers=[router])]).build()

    report = check(app, ("chat.read",))

    assert codes(report) == ["canon.composition.E003"] * 2
    assert "matches 2 operations" in report.issues[0].hint


def catalog(**options: Any) -> FastAPI:
    router = Router(namespace="catalog")
    router.get("/search", operation_id="catalog_search", requires=signed_in)(list)

    @router.mcp.tool()
    async def search() -> str:
        return "ok"

    @router.mcp.tool(requires=signed_in)
    async def order() -> str:
        return "ok"

    return Application(
        features=[Feature(name="catalog", routers=[router])],
        integrations=[Mcp(**options)],
    ).build()


def test_mcp_operations_need_their_own_entry() -> None:
    app = catalog()

    open_tool = check(app)
    wrong_list = check(app, operations=("catalog_search",))

    [issue] = open_tool.issues
    assert issue.message == "MCP tool 'catalog_search' has no gate"
    assert "list 'catalog_search' under public-mcp-operations" in issue.hint
    assert codes(wrong_list) == ["canon.composition.E003", "canon.composition.E004"]
    assert check(app, mcp=("catalog_search",)).issues == ()
    assert codes(check(app, mcp=("catalog_search", "catalog_order"))) == [
        "canon.composition.E004"
    ]


def test_mount_policy_uses_effective_gates_and_namespace() -> None:
    feature = Feature(
        name="catalog",
        integrations=[
            McpMount(server=FastMCP("Private"), namespace="private"),
            McpMount(server=FastMCP("Help"), namespace="help", requires=public),
        ],
    )
    app = Application(
        features=[feature], integrations=[Mcp()], requires=signed_in
    ).build(FastAPI())

    [issue] = check(app).issues
    assert issue.message == "MCP mount 'help' has no gate"
    assert check(app, mcp=("mount:help",)).issues == ()


def test_an_authenticated_endpoint_protects_mcp_operations() -> None:
    app = catalog(auth=StaticTokenVerifier(tokens={"secret": {"client_id": "agent"}}))

    with TestClient(app) as client:
        anonymous = client.post("/mcp/", json={})

    assert anonymous.status_code == 401
    assert check(app).issues == ()
    assert codes(check(app, mcp=("catalog_search",))) == ["canon.composition.E004"]


_MAIN = """
from fastapi_canon import Application, Feature, Router

health = Router(namespace="health")


@health.get("/health")
async def get() -> str:
    return "ok"


app = Application(features=[Feature(name="health", routers=[health])])
other = Application()
"""
_CONFIG = """
app = "main:app"

[checks.composition]
require-gates = true
"""


def _check(root: Path, config: str, *options: str) -> tuple[int, dict[str, Any]]:
    (root / "main.py").write_text(_MAIN, encoding="utf-8")
    (root / "fastapi-canon.toml").write_text(dedent(config), encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--format",
            "json",
            *options,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    (application,) = json.loads(result.stdout)["applications"]
    return result.returncode, application["report"]


def _gates(report: dict[str, Any]) -> dict[str, Any] | None:
    checks = {check["name"]: check for check in report["checks"]}
    return checks.get("composition.gates")


def test_the_command_fails_until_the_operation_is_listed(tmp_path: Path) -> None:
    status, report = _check(tmp_path, _CONFIG)

    assert status == 1
    [issue] = report["issues"]
    assert (issue["code"], issue["locations"]) == (
        "canon.composition.E003",
        ["main.py:7"],
    )
    assert _gates(report) == {
        "name": "composition.gates",
        "status": "failed",
        "reason": None,
    }

    status, report = _check(
        tmp_path, _CONFIG + 'public-operations = ["health.get"]', "--require-complete"
    )

    assert (status, report["issues"]) == (0, [])
    passed = _gates(report)
    assert passed is not None
    assert passed["status"] == "passed"


@pytest.mark.parametrize(
    ("config", "options"),
    [
        pytest.param('app = "main:app"', (), id="not-configured"),
        pytest.param(_CONFIG, ("--app", "main:other"), id="another-target"),
    ],
)
def test_the_command_runs_the_check_only_for_the_configured_target(
    tmp_path: Path, config: str, options: tuple[str, ...]
) -> None:
    status, report = _check(tmp_path, config, *options)

    assert (status, report["issues"]) == (0, [])
    assert _gates(report) is None


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(
            'workers = ["jobs:worker", "jobs:idle"]'
            + _CONFIG
            + 'public-operations = ["health.get"]',
            id="next-to-the-app",
        ),
        pytest.param(_CONFIG.replace("main:app", "jobs:worker"), id="as-the-app"),
    ],
)
def test_the_command_covers_the_routers_of_a_worker(
    tmp_path: Path, config: str
) -> None:
    (tmp_path / "jobs.py").write_text(
        dedent(
            """
            from fastapi_canon import Router, Worker

            probes = Router(namespace="probes")


            @probes.get("/live")
            async def live() -> str:
                return "ok"


            worker = Worker("jobs", routers=[probes])
            idle = Worker("idle")
            """
        ),
        encoding="utf-8",
    )

    status, report = _check(tmp_path, config)

    assert status == 1
    [issue] = report["issues"]
    assert issue["message"] == (
        "Worker 'jobs': Operation 'probes.live' (GET /live) has no gate"
    )
    assert issue["locations"] == ["jobs.py:7"]


def test_the_command_skips_the_check_after_a_composition_error(tmp_path: Path) -> None:
    (tmp_path / "broken.py").write_text(
        dedent(
            """
            from fastapi_canon import Application, Feature, Router

            router = Router()
            router.get("/first", operation_id="read")(list)
            router.get("/second", operation_id="read")(list)
            app = Application(features=[Feature(name="broken", routers=[router])])
            """
        ),
        encoding="utf-8",
    )

    status, report = _check(tmp_path, _CONFIG.replace("main:app", "broken:app"))

    assert status == 1
    assert _gates(report) == {
        "name": "composition.gates",
        "status": "skipped",
        "reason": "Did not pass: routing.operation_ids",
    }
