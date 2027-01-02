from collections.abc import Callable
from pathlib import Path

import pytest

from fastapi_canon.checks import ContractReport, analyze_error_contracts
from fastapi_canon.cli import main

PRELUDE = """
from collections.abc import AsyncIterator
from fastapi_canon import Application, Error, Feature, Router, WebSocket, gate, public

class Limited(Exception):
    pass

class Expired(Exception):
    pass

limited = Error(error=Limited, status=429, code="limited")

@gate()
def within_quota() -> bool:
    raise Limited()

@gate()
def signed_in() -> bool:
    raise Expired()

@gate(raises=[limited])
def declared() -> bool:
    raise Limited()

@gate()
def allowed() -> bool:
    return True

router = Router(namespace="jobs", ROUTER)
parent = Router(include=[router], PARENT)
feature = Feature(name="jobs", routers=[parent])
other = Feature(name="other", routers=[Router()])
"""
HTTP = """
@router.get("/", {options})
async def handler() -> None:
    {body}
"""
SSE = """
@router.sse.get("/", {options})
async def handler() -> AsyncIterator[int]:
    yield 1
"""
MCP = """
@router.mcp.tool({options})
async def handler() -> None:
    {body}
"""
SOCKET = """
@router.socket("/live", {options})
async def handler() -> None:
    {body}
"""
METHOD = """
@router.ws.method({options})
async def handler() -> None:
    {body}
"""
WEBRTC = """
@router.webrtc("/video", {options})
async def handler() -> AsyncIterator[None]:
    yield None
"""
GATED = "Application(features=[feature], requires=within_quota)"
CONNECTION = "websocket=WebSocket('/calls')"

type Analyze = Callable[..., ContractReport]


@pytest.fixture
def analyze(tmp_path: Path) -> Analyze:
    def run(
        declarations: str,
        *,
        operation: str = HTTP,
        router: str = "",
        parent: str = "",
        options: str = "",
        body: str = "return None",
    ) -> ContractReport:
        handler = operation.format(options=options, body=body)
        prelude = PRELUDE.replace("ROUTER", router).replace("PARENT", parent)
        (tmp_path / "api.py").write_text(
            f"{prelude}\n{declarations}\n{handler}", encoding="utf-8"
        )
        return analyze_error_contracts([tmp_path])

    return run


def undeclared(report: ContractReport) -> list[str]:
    [operation] = report.operations
    assert operation.complete
    return sorted(
        item.message.partition(":")[0].removeprefix("api.")
        for item in operation.diagnostics
    )


@pytest.mark.parametrize(
    "operation",
    [HTTP, SSE, MCP, SOCKET, METHOD, WEBRTC],
    ids=["http", "sse", "mcp", "socket", "method", "webrtc"],
)
def test_inheriting_operations_report_undeclared_errors_of_the_application_gate(
    analyze: Analyze, operation: str
) -> None:
    report = analyze(GATED, operation=operation)

    assert undeclared(report) == ["Limited"]


@pytest.mark.parametrize(
    "operation",
    [HTTP, MCP, SOCKET, METHOD, WEBRTC],
    ids=["http", "mcp", "socket", "method", "webrtc"],
)
@pytest.mark.parametrize("requirement", ["allowed", "public"])
@pytest.mark.parametrize(
    "options, router, parent",
    [
        ("requires={}", "", ""),
        ("", "requires={}", ""),
        ("", "", "requires={}"),
    ],
    ids=["operation", "router", "parent"],
)
def test_declared_access_replaces_the_application_gate(
    analyze: Analyze,
    operation: str,
    requirement: str,
    options: str,
    router: str,
    parent: str,
) -> None:
    report = analyze(
        GATED,
        operation=operation,
        router=router.format(requirement),
        parent=parent.format(requirement),
        options=options.format(requirement),
    )

    assert undeclared(report) == []


@pytest.mark.parametrize("options", ["", "requires=allowed", "requires=public"])
def test_router_connections_take_the_application_gate_at_the_handshake(
    analyze: Analyze, options: str
) -> None:
    report = analyze(GATED, operation=METHOD, router=CONNECTION, options=options)

    assert undeclared(report) == ["Limited"]


@pytest.mark.parametrize(
    "router, parent",
    [
        (f"{CONNECTION}, requires=allowed", ""),
        ("websocket=WebSocket('/calls', requires=allowed)", ""),
        ("websocket=WebSocket('/calls', requires=public)", ""),
        (CONNECTION, "requires=allowed"),
    ],
    ids=["router", "connection", "public-connection", "parent"],
)
def test_access_declared_for_a_router_connection_replaces_the_application_gate(
    analyze: Analyze, router: str, parent: str
) -> None:
    report = analyze(GATED, operation=METHOD, router=router, parent=parent)

    assert undeclared(report) == []


def test_an_empty_requirement_inherits_the_application_gate(analyze: Analyze) -> None:
    report = analyze(GATED, options="requires=[]")

    assert undeclared(report) == ["Limited"]


@pytest.mark.parametrize("options", ["", "raises=[limited]"])
def test_errors_declared_by_the_application_gate_cover_the_operation(
    analyze: Analyze, options: str
) -> None:
    report = analyze(
        "Application(features=[feature], requires=declared)",
        options=options,
        body="raise Limited()",
    )

    assert undeclared(report) == []


@pytest.mark.parametrize(
    "declarations, expected",
    [
        (
            f"{GATED}\nApplication(features=[other], requires=signed_in)",
            ["Limited"],
        ),
        (
            f"{GATED}\nApplication(features=[other, feature], requires=signed_in)",
            ["Expired", "Limited"],
        ),
        (
            "group = Router(include=[router])\n"
            "grouped = Feature(name='grouped', routers=[group])\n"
            "Application(features=[grouped], requires=signed_in)\n"
            "Application(features=[other], requires=within_quota)",
            ["Expired"],
        ),
        (
            f"{GATED}\n"
            "def create(features):\n"
            "    return Application(features=features, requires=signed_in)",
            ["Expired", "Limited"],
        ),
        (
            f"{GATED}\n"
            "group = Router()\n"
            "def mount(child): group.include_router(child)\n"
            "mount(router)\n"
            "grouped = Feature(name='grouped', routers=[group])\n"
            "Application(features=[grouped], requires=signed_in)",
            ["Expired", "Limited"],
        ),
        (
            "def build(): return Feature(name='built', routers=[router])\n"
            "Application(features=[build()], requires=signed_in)\n"
            "Application(features=[other], requires=within_quota)",
            ["Expired", "Limited"],
        ),
        (
            "shared = [feature]\n"
            "Application(features=[*shared, other], requires=signed_in)\n"
            "Application(features=[other] + [], requires=within_quota)",
            ["Expired"],
        ),
    ],
    ids=[
        "separate",
        "shared",
        "included",
        "unknown-features",
        "unknown-include",
        "unknown-feature",
        "composed-lists",
    ],
)
def test_operations_check_the_gate_of_every_application_that_may_serve_them(
    analyze: Analyze, declarations: str, expected: list[str]
) -> None:
    report = analyze(declarations)

    assert undeclared(report) == expected


def test_gate_errors_cover_a_shared_operation_only_if_every_application_declares_them(
    analyze: Analyze,
) -> None:
    report = analyze(
        "Application(features=[feature], requires=declared)\n"
        "Application(features=[feature])",
        body="raise Limited()",
    )

    assert undeclared(report) == ["Limited"]


@pytest.mark.parametrize(
    "application",
    [
        "Application(features=[feature], requires=load())",
        "options = {}\nApplication(features=[feature], **options)",
    ],
    ids=["unresolved", "expanded"],
)
def test_unresolved_application_gates_are_incomplete(
    analyze: Analyze, application: str
) -> None:
    report = analyze(application)

    assert report.incomplete == 1


def test_public_operations_pass_require_complete(
    analyze: Analyze, tmp_path: Path
) -> None:
    analyze(GATED, options="requires=public")

    assert main(["check", "errors", "--require-complete", str(tmp_path)]) == 0
