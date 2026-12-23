import inspect
from pathlib import Path

import fastmcp.exceptions
import mcp.shared.exceptions
import pytest

from fastapi_canon import Error
from fastapi_canon.checks import analyze_error_contracts
from fastapi_canon.integrations.mcp import DeclaredToolError, McpServer

LIBRARY_EXCEPTIONS = sorted(
    f"{module.__name__}.{name}"
    for module in (fastmcp.exceptions, mcp.shared.exceptions)
    for name, value in vars(module).items()
    if inspect.isclass(value)
    and issubclass(value, Exception)
    and not issubclass(value, Warning)
)


@pytest.mark.parametrize("name", [*LIBRARY_EXCEPTIONS, "mcp.MCPError"])
async def test_checker_reports_exactly_the_tool_errors_that_raises_can_map(
    tmp_path: Path, name: str
) -> None:
    module, _, attribute = name.rpartition(".")
    (tmp_path / "api.py").write_text(
        f"""
from {module} import {attribute}
from fastapi_canon.integrations.mcp import McpServer

class Refused({attribute}):
    def __init__(self) -> None:
        Exception.__init__(self, "refused")

tools = McpServer("Tools")

@tools.tool
def refuse() -> None:
    raise Refused()
""",
        encoding="utf-8",
    )
    base = {
        "fastmcp.exceptions": fastmcp.exceptions,
        "mcp.shared.exceptions": mcp.shared.exceptions,
        "mcp": mcp,
    }[module]
    refused = type(
        "Refused",
        (getattr(base, attribute),),
        {"__init__": lambda self: Exception.__init__(self, "refused")},
    )
    server = McpServer(
        "Tools", raises=[Error(error=refused, status=409, code="refused")]
    )

    @server.tool
    def refuse() -> None:
        raise refused()

    [tool] = await server.list_tools()
    with pytest.raises(Exception) as raised:
        await tool.run({})
    report = analyze_error_contracts([tmp_path])

    mapped = isinstance(raised.value, DeclaredToolError)
    assert report.gaps == int(mapped)
    assert report.incomplete == 0
