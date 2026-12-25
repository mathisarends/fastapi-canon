import json
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

import fastapi_canon.cli as canon_cli

PRELUDE = """
from collections.abc import AsyncIterator
from fastapi_canon import Error, Feature, Router, gate
from fastapi_canon.integrations.mcp import McpServer
from fastapi_canon.integrations.webrtc import Peer, webrtc

class Missing(Exception):
    pass

missing = Error(error=Missing, status=404, code="missing")
router = Router(namespace="media")
jobs = Router(namespace="jobs")
tools = McpServer("Jobs")
feature = Feature(name="jobs", routers=[jobs], errors=[missing])
"""

HANDLERS = {
    "message stream": """
@jobs.ws.stream({raises})
async def handler(job_id: str) -> AsyncIterator[int]:
    raise Missing()
    yield 0
""",
    "binary stream": """
@router.stream("/frames", {raises})
async def handler() -> AsyncIterator[bytes]:
    raise Missing()
    yield b""
""",
    "socket": """
@router.socket("/ping", {raises})
async def handler(message: int) -> int:
    raise Missing()
""",
    "webrtc": """
@webrtc("/video", {raises})
async def handler() -> AsyncIterator[Peer]:
    raise Missing()
    yield
""",
    "tool": """
@tools.tool({raises})
async def handler(job_id: str) -> int:
    raise Missing()
""",
}
TRANSPORTS = {
    "message stream": "websocket",
    "binary stream": "websocket",
    "socket": "websocket",
    "webrtc": "webrtc",
    "tool": "mcp",
}
OWNERS = {
    "message stream": 'Router(namespace="jobs"',
    "binary stream": 'Router(namespace="media"',
    "socket": 'Router(namespace="media"',
    "tool": 'McpServer("Jobs"',
}


@pytest.fixture
def analyze(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Callable[..., dict[str, Any]]:
    def run(source: str, prelude: str = PRELUDE) -> dict[str, Any]:
        (tmp_path / "api.py").write_text(dedent(prelude + source), encoding="utf-8")
        canon_cli.main(["check", "errors", str(tmp_path), "--format", "json"])
        report: dict[str, Any] = json.loads(capsys.readouterr().out)
        return report

    return run


def gaps(report: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [
        (operation["transport"], item["code"], item["message"])
        for operation in report["operations"]
        for item in operation["diagnostics"]
        if item["code"] != "CAN004"
    ]


@pytest.mark.parametrize("form", HANDLERS)
def test_undeclared_errors_are_reported_on_every_transport(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(HANDLERS[form].format(raises=""))

    assert gaps(report) == [
        (TRANSPORTS[form], "CAN001", "api.Missing: api.missing is missing from raises")
    ]
    assert report["operations"][0]["complete"]


@pytest.mark.parametrize("form", HANDLERS)
def test_errors_declared_on_the_handler_are_accepted(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(HANDLERS[form].format(raises="raises=[missing]"))

    assert gaps(report) == []
    assert [item["function"] for item in report["operations"]] == ["api.handler"]


@pytest.mark.parametrize("form", OWNERS)
def test_errors_declared_on_the_owner_are_accepted(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    owner = OWNERS[form]
    report = analyze(
        HANDLERS[form].format(raises=""),
        PRELUDE.replace(owner, f"{owner}, raises=[missing]"),
    )

    assert gaps(report) == []
    assert len(report["operations"]) == 1


def test_parent_router_errors_do_not_cover_stream_bodies(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        HANDLERS["binary stream"].format(raises="")
        + "\nparent = Router(raises=[missing], include=[router])\n"
    )

    assert [code for _, code, _ in gaps(report)] == ["CAN001"]


@pytest.mark.parametrize("form", ["binary stream", "socket", "webrtc"])
def test_handshake_gates_are_followed(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(
        """
class Denied(Exception):
    pass

denied = Error(error=Denied, status=403, code="denied")

@gate(denied=denied)
def admit() -> bool:
    raise Missing()
"""
        + HANDLERS[form]
        .format(raises="requires=admit")
        .replace("    raise Missing()\n", "    pass\n")
    )

    assert [code for _, code, _ in gaps(report)] == ["CAN001"]


@pytest.mark.parametrize(
    "declaration", ['@tools.resource("jobs://all")', "@tools.prompt"]
)
def test_resources_and_prompts_are_incomplete(
    analyze: Callable[..., dict[str, Any]], declaration: str
) -> None:
    report = analyze(f"""
{declaration}
def handler() -> str:
    raise Missing()
""")

    assert [(item["transport"], item["complete"]) for item in report["operations"]] == [
        ("mcp", False)
    ]
    assert report["contract_gaps"] == 0


ROUTER_OPERATIONS = {
    "tool": "@jobs.mcp.tool({raises})",
    "resource": '@jobs.mcp.resource("jobs://all", {raises})',
    "prompt": "@jobs.mcp.prompt({raises})",
}
ROUTER_HANDLER = """
{declaration}
async def handler() -> str:
    raise Missing()
"""


def router_operation(form: str, raises: str = "") -> str:
    declaration = ROUTER_OPERATIONS[form].format(raises=raises)
    return ROUTER_HANDLER.format(declaration=declaration)


@pytest.mark.parametrize("form", ROUTER_OPERATIONS)
def test_router_mcp_operations_report_undeclared_errors(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(router_operation(form))

    assert gaps(report) == [
        ("mcp", "CAN001", "api.Missing: api.missing is missing from raises")
    ]
    assert report["incomplete_operations"] == 0


@pytest.mark.parametrize("form", ROUTER_OPERATIONS)
def test_router_mcp_operations_accept_their_own_errors(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(router_operation(form, "raises=[missing]"))

    assert gaps(report) == []
    assert [item["function"] for item in report["operations"]] == ["api.handler"]


def test_router_errors_cover_mcp_operations(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    owner = 'Router(namespace="jobs"'
    prelude = PRELUDE.replace(owner, f"{owner}, raises=[missing]")

    report = analyze(router_operation("tool"), prelude)

    assert gaps(report) == []
    assert report["incomplete_operations"] == 0


def test_parent_router_errors_cover_mcp_operations(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        router_operation("tool").replace("@jobs.", "@router.")
        + "\nparent = Router(raises=[missing], include=[router])\n"
    )

    assert gaps(report) == []
    assert report["incomplete_operations"] == 0


def test_router_gates_are_followed_for_mcp_operations(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        """
class Denied(Exception):
    pass

denied = Error(error=Denied, status=403, code="denied")

@gate(denied=denied)
def admit() -> bool:
    raise Missing()

guarded = Router(namespace="guarded", requires=admit)

@guarded.mcp.tool
async def handler() -> str:
    return "ok"
"""
    )

    assert [code for _, code, _ in gaps(report)] == ["CAN001"]


def test_assigned_mcp_routes_are_followed(
    analyze: Callable[..., dict[str, Any]], tmp_path: Path
) -> None:
    (tmp_path / "tools.py").write_text(
        "from api import Missing, mcp\n\n"
        "@mcp.tool(raises=[])\n"
        "async def find() -> int:\n"
        "    raise Missing()\n",
        encoding="utf-8",
    )
    report = analyze(
        """
mcp = jobs.mcp

@mcp.prompt
async def suggest() -> str:
    return "Suggest a job"
"""
    )

    assert {
        operation["function"]: [item["code"] for item in operation["diagnostics"]]
        for operation in report["operations"]
    } == {"api.suggest": [], "tools.find": ["CAN001"]}
    assert report["incomplete_operations"] == 0


def test_plain_fastmcp_servers_and_unrelated_decorators_are_ignored(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
from fastmcp import FastMCP

class Registry:
    def stream(self, path: str): return lambda function: function
    def socket(self, path: str): return lambda function: function
    def tool(self, function): return function

plain = FastMCP("Plain")
registry = Registry()

@plain.tool
def first() -> None:
    raise Missing()

@registry.stream("/a")
def second() -> None:
    raise Missing()

@registry.socket("/b")
def third() -> None:
    raise Missing()

@registry.tool
def fourth() -> None:
    raise Missing()
""")

    assert report["operations"] == []


@pytest.mark.parametrize(
    ("declaration", "decorator"),
    [
        ("Custom()", '@owner.stream("/frames")'),
        ("Custom()", '@owner.socket("/ping")'),
        ("create_router()", '@owner.stream("/frames")'),
        ("untyped()", '@owner.socket("/ping")'),
        ('CustomServer("Jobs")', "@owner.tool"),
        ("create_server()", "@owner.tool"),
    ],
)
def test_handlers_of_indirect_owners_are_incomplete(
    analyze: Callable[..., dict[str, Any]], declaration: str, decorator: str
) -> None:
    report = analyze(f"""
class Custom(Router):
    pass

class CustomServer(McpServer):
    pass

def create_router() -> Router:
    return Router()

def create_server() -> McpServer:
    return McpServer("Jobs")

def untyped():
    return Router()

owner = {declaration}

{decorator}
async def handler() -> None:
    raise Missing()
""")

    assert [item["complete"] for item in report["operations"]] == [False]
    assert report["contract_gaps"] == 0


def test_nested_declarations_are_incomplete(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
def register(path: str) -> None:
    @router.stream(path)
    async def frames() -> AsyncIterator[bytes]:
        yield b""

    @webrtc(path)
    async def video() -> AsyncIterator[Peer]:
        yield

    @tools.tool
    async def job() -> int:
        return 1
""")

    assert [item["complete"] for item in report["operations"]] == [False] * 3


GATE = """
class Denied(Exception):
    pass

denied = Error(error=Denied, status=403, code="denied")

@gate(denied=denied, raises=[{raises}])
def admit() -> bool:
    {body}
"""


@pytest.mark.parametrize("form", ["binary stream", "socket"])
def test_gate_errors_do_not_cover_failures_after_acceptance(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(
        GATE.format(raises="missing", body="return True")
        + HANDLERS[form].format(raises="requires=admit")
    )

    assert [code for _, code, _ in gaps(report)] == ["CAN001"]


@pytest.mark.parametrize(
    ("raises", "expected"), [("", ["CAN001"]), ("raises=[missing],", [])]
)
def test_parent_router_gates_are_followed_during_the_handshake(
    analyze: Callable[..., dict[str, Any]], raises: str, expected: list[str]
) -> None:
    report = analyze(
        GATE.format(raises="", body="raise Missing()")
        + f"""
@router.socket("/ping")
async def handler(message: int) -> int:
    return message

parent = Router({raises} requires=admit, include=[router])
"""
    )

    assert [code for _, code, _ in gaps(report)] == expected


def test_nested_handlers_follow_local_owners(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
class Registry:
    def tool(self, function): return function

def create() -> McpServer:
    local = McpServer("Local")

    @local.tool
    def created() -> None:
        raise Missing()

    return local

def register(server: McpServer, owner: Router, other: Registry) -> None:
    @server.tool
    def tool() -> None:
        raise Missing()

    @owner.ws.method
    async def method() -> None:
        raise Missing()

    @other.tool
    def unrelated() -> None:
        raise Missing()
""")

    assert [
        item["function"].split(".")[-1].split(":")[0] for item in report["operations"]
    ] == [
        "created",
        "tool",
        "method",
    ]
    assert report["incomplete_operations"] == 3


def test_registered_tools_are_compared_like_decorated_tools(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
def handler() -> None:
    raise Missing()

tools.add_tool(handler)
tools.tool(handler, name="undeclared")
tools.tool("named")(handler)
tools.tool(handler, raises=[missing])
tools.tool("declared", raises=[missing])(handler)
""")

    assert [
        (item["function"], item["transport"], [d["code"] for d in item["diagnostics"]])
        for item in report["operations"]
    ] == [
        ("api.handler", "mcp", codes)
        for codes in (["CAN001"], ["CAN001"], ["CAN001"], [], [])
    ]
    assert report["incomplete_operations"] == 0


def test_tools_registered_with_unresolved_values_are_incomplete(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
from fastmcp.tools import FunctionTool

class Registry:
    def add_tool(self, function): return function

def handler() -> None:
    raise Missing()

registry = Registry()
registry.add_tool(handler)
tools.add_tool(FunctionTool.from_function(handler))

def register(server: McpServer, other: Registry) -> None:
    server.add_tool(handler)
    other.add_tool(handler)

NAME = "named"

@tools.tool(NAME)
def named() -> None:
    return None
""")

    assert [item["complete"] for item in report["operations"]] == [True, False, False]
    assert report["contract_gaps"] == 0
