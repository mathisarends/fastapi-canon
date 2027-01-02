from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.checks.contracts import analyze_error_contracts
from fastapi_canon.checks.policy import Policy
from fastapi_canon.checks.structure import analyze_structure

_RULES = ["redundancy/transport-raises", "redundancy/raises-group"]
_ERRORS = """
from fastapi_canon.error import Conflict, NotFound, Unavailable
class Down(Exception): ...
class Missing(Exception): ...
class Taken(Exception): ...
DOWN = Unavailable(Down)
MISSING = NotFound(Missing)
TAKEN = Conflict(Taken)
PAIR = (MISSING, TAKEN)
"""
_HEADER = """
import errors
from fastapi_canon import Router
router = Router({options})
mcp = router.mcp
@router.get("/health")
async def health() -> int: ...
"""


def _messages(root: Path, source: str, *, options: str = "") -> dict[str, str]:
    (root / "errors.py").write_text(_ERRORS, encoding="utf-8")
    body = _HEADER.format(options=options) + dedent(source)
    (root / "router.py").write_text(body, encoding="utf-8")
    policy = Policy((root,))
    report = analyze_structure(policy, policy.enabled(_RULES), root)
    return {f"{item.code}:{item.line}": item.message for item in report.diagnostics}


def test_transports_of_one_handler_share_a_named_tuple(tmp_path: Path) -> None:
    source = """
        @router.post("/jobs", raises=[errors.MISSING, errors.TAKEN])
        @router.ws.method(raises=(errors.TAKEN, errors.MISSING))
        async def create() -> int: ...
        @router.webrtc("/jobs", raises=[errors.MISSING, errors.DOWN])
        @mcp.resource("jobs://all", raises=[errors.MISSING, errors.DOWN])
        async def _watch(): ...
    """
    assert _messages(tmp_path, source) == {
        "redundancy/transport-raises:11": "Bind errors.MISSING, errors.TAKEN to a "
        "tuple such as _CREATE_ERRORS and use it for HTTP and WebSocket.",
        "redundancy/transport-raises:14": "Bind errors.MISSING, errors.DOWN to a "
        "tuple such as _WATCH_ERRORS and use it for MCP and WebRTC.",
    }


def test_mcp_operation_repeats_the_errors_of_its_route(tmp_path: Path) -> None:
    source = """
        tools = Router(namespace="tools")
        @router.post("/jobs", raises=[errors.MISSING, errors.TAKEN])
        @mcp.tool(raises=(errors.TAKEN, errors.MISSING))
        async def create() -> int: ...
        @router.sse.get("/jobs", raises=[errors.MISSING, errors.DOWN])
        @tools.mcp.resource("jobs://all", raises=[errors.MISSING])
        async def watch(): ...
        @mcp.prompt(raises=errors.PAIR)
        @router.get("/jobs", raises=errors.PAIR)
        async def read() -> int: ...
    """
    assert _messages(tmp_path, source) == {
        "redundancy/transport-raises:11": "@mcp.tool takes errors.MISSING, "
        "errors.TAKEN from the route of create. Drop the repeat.",
        "redundancy/transport-raises:14": "@tools.mcp.resource takes errors.MISSING "
        "from the route of watch. Drop the repeat.",
        "redundancy/transport-raises:16": "@mcp.prompt takes errors.MISSING, "
        "errors.TAKEN from the route of read. Drop the repeat.",
    }


def test_errors_only_the_mcp_operation_declares_stay(tmp_path: Path) -> None:
    source = """
        @router.post("/jobs", raises=[errors.MISSING])
        @mcp.tool(raises=[errors.TAKEN, errors.DOWN])
        async def create() -> int: ...
        @router.post("/runs")
        @mcp.tool(raises=[errors.MISSING, build()])
        async def run() -> int: ...
    """
    assert _messages(tmp_path, source) == {}


def test_handlers_of_one_router_share_a_named_tuple(tmp_path: Path) -> None:
    source = """
        @router.get("/a", raises=[errors.MISSING, errors.TAKEN])
        async def a() -> int: ...
        @router.get("/b", raises=(errors.TAKEN, errors.MISSING))
        @router.post("/b", raises=(errors.TAKEN, errors.MISSING))
        async def b() -> int: ...
        @mcp.tool(raises=[*errors.PAIR, errors.MISSING])
        async def c() -> int: ...
        @router.get("/d", raises=[errors.MISSING, errors.TAKEN, errors.DOWN])
        async def d() -> int: ...
    """
    assert _messages(tmp_path, source) == {
        "redundancy/raises-group:10": "3 handlers declare errors.MISSING, errors.TAKEN. "
        "Bind them once as a named tuple."
    }


@pytest.mark.parametrize(
    ("http", "tool"),
    [
        pytest.param("errors.PAIR", "errors.PAIR", id="named"),
        pytest.param("[*errors.PAIR]", "[*errors.PAIR]", id="unpacked"),
        pytest.param("[errors.MISSING]", "[errors.MISSING]", id="one-error"),
        pytest.param(
            "[errors.MISSING, errors.TAKEN]",
            "[errors.MISSING, errors.DOWN]",
            id="different-errors",
        ),
        pytest.param(
            "[errors.MISSING, build()]", "[errors.MISSING, build()]", id="unresolved"
        ),
    ],
)
def test_transport_raises_needs_the_same_errors_written_twice(
    tmp_path: Path, http: str, tool: str
) -> None:
    source = f"""
        @router.post("/jobs", raises={http})
        @router.ws.method(raises={tool})
        async def create() -> int: ...
    """
    assert _messages(tmp_path, source) == {}


def test_one_transport_is_not_a_transport_pair(tmp_path: Path) -> None:
    source = """
        @router.post("/jobs", raises=[errors.MISSING, errors.TAKEN])
        @router.put("/jobs", raises=[errors.MISSING, errors.TAKEN])
        async def create() -> int: ...
    """
    assert _messages(tmp_path, source) == {}


@pytest.mark.parametrize(
    ("options", "raises"),
    [
        pytest.param("", ["errors.PAIR"] * 3, id="named"),
        pytest.param("", ["[errors.MISSING, errors.TAKEN]"] * 2, id="two-handlers"),
        pytest.param(
            "raises=[errors.MISSING]",
            ["[errors.MISSING, errors.TAKEN]"] * 3,
            id="on-the-router",
        ),
    ],
)
def test_raises_group_needs_three_handlers_with_the_same_errors(
    tmp_path: Path, options: str, raises: list[str]
) -> None:
    source = "".join(
        f"@mcp.tool(raises={value})\nasync def op{index}() -> int: ...\n"
        for index, value in enumerate(raises)
    )
    assert _messages(tmp_path, source, options=options) == {}


def test_errors_that_belong_on_the_router_do_not_form_a_group(tmp_path: Path) -> None:
    files = {"errors.py": _ERRORS, "router.py": "import errors\n"}
    files["router.py"] += "from fastapi_canon import Router\nrouter = Router()\n"
    for name in ("a", "b", "c"):
        files["router.py"] += (
            f'@router.get("/{name}", raises=[errors.MISSING, errors.TAKEN])\n'
            f"async def {name}() -> int: ...\n"
        )
    for name, body in files.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    policy = Policy((tmp_path,))
    enabled = policy.enabled([*_RULES, "redundancy/shared-raises"])
    report = analyze_structure(policy, enabled, tmp_path)
    assert [item.code for item in report.diagnostics] == ["redundancy/shared-raises"]


def test_repairs_keep_the_error_analysis(tmp_path: Path) -> None:
    source = """
        _ERRORS = (errors.MISSING, errors.TAKEN)
        @router.get("/a", raises=RAISES)
        @mcp.tool(REPEAT)
        async def a() -> int:
            raise errors.Missing
        @router.get("/b", raises=RAISES)
        async def b() -> int:
            if await a():
                raise errors.Taken
            raise errors.Down
        @mcp.tool(raises=RAISES)
        async def c() -> int:
            return await b()
        @router.get("/d")
        async def d() -> int:
            raise errors.Missing
    """
    written = source.replace("REPEAT", "raises=RAISES").replace(
        "RAISES", "[errors.MISSING, errors.TAKEN]"
    )
    assert set(_messages(tmp_path, written)) == {
        "redundancy/transport-raises:11",
        "redundancy/raises-group:12",
    }
    expected = _diagnostics(tmp_path)
    assert {code for _, _, code, _ in expected} == {"CAN001", "CAN002", "CAN004"}
    repaired = source.replace("REPEAT", "").replace("RAISES", "_ERRORS")
    assert _messages(tmp_path, repaired) == {}
    unused = ("router.a", "mcp", "CAN004")
    assert _diagnostics(tmp_path) == [item for item in expected if item[:3] != unused]
    assert unused in {item[:3] for item in expected}


def _diagnostics(root: Path) -> list[tuple[str, str, str, str]]:
    return [
        (operation.function, operation.transport, item.code, item.message)
        for operation in analyze_error_contracts([root]).operations
        for item in operation.diagnostics
    ]
