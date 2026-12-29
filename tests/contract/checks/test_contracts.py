import inspect
from pathlib import Path

import fastmcp.exceptions
import mcp.shared.exceptions
import pytest

from fastapi_canon import Error, Router, public
from fastapi_canon.checks import analyze_error_contracts
from tests.fixtures.mcp import application, connected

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
from fastapi_canon import Router

class Refused({attribute}):
    def __init__(self) -> None:
        Exception.__init__(self, "refused")

tools = Router(namespace="tools")

@tools.mcp.tool()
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
    router = Router(
        namespace="portfolio",
        requires=public,
        raises=[Error(error=refused, status=409, code="refused")],
    )

    @router.mcp.tool()
    def refuse() -> None:
        raise refused()

    async with connected(application(router, [])) as client:
        try:
            result = await client.call_tool("portfolio_refuse", raise_on_error=False)
            answer = str(result.content)
        except mcp.MCPError as error:
            answer = str(error)
    report = analyze_error_contracts([tmp_path])

    mapped = '"code": "refused"' in answer
    assert report.gaps == int(mapped)
    assert report.incomplete == 0
