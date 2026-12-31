import json

import pytest
from fastapi import FastAPI
from fastmcp.exceptions import McpError

from fastapi_canon import Application, Error, Feature, Router
from fastapi_canon.integrations.logging import Logging
from fastapi_canon.integrations.mcp import Mcp
from tests.fixtures.mcp import connected


class Missing(Exception):
    pass


async def test_mcp_logs_only_declared_names_and_codes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    router = Router(namespace="portfolio")
    missing = Error(error=Missing, status=404, code="missing")

    @router.mcp.tool(raises=[missing])
    async def find(symbol: str) -> str:
        raise Missing(symbol)

    @router.mcp.prompt()
    async def review(text: str) -> str:
        return text

    @router.mcp.resource("portfolio://{symbol}", raises=[missing])
    async def report(symbol: str) -> str:
        if symbol == "private-missing":
            raise Missing(symbol)
        return symbol

    app = Application(
        service="reports",
        features=[Feature(name="portfolio", routers=[router])],
        integrations=[Logging(), Mcp(mask_error_details=True)],
    ).build(FastAPI())
    async with connected(app) as client:
        result = await client.call_tool(
            "portfolio_find", {"symbol": "private-symbol"}, raise_on_error=False
        )
        assert result.is_error
        await client.get_prompt("portfolio_review", {"text": "private-text"})
        await client.read_resource("portfolio://portfolio/private-uri")
        with pytest.raises(McpError):
            await client.read_resource("portfolio://portfolio/private-missing")

    output = capsys.readouterr().err
    records = [json.loads(line) for line in output.splitlines()]
    tool, prompt, resource, failed = [
        r for r in records if r["logger"] == "fastapi_canon.operations"
    ]
    assert tool["event"] == "mcp.tool.completed"
    assert tool["operation"] == "portfolio_find"
    assert tool["outcome"] == "error" and tool["problem_code"] == "missing"
    assert prompt["event"] == "mcp.prompt.completed"
    assert prompt["operation"] == "portfolio_review"
    assert resource["event"] == "mcp.resource.completed"
    assert resource["operation"] is None
    assert resource["outcome"] == prompt["outcome"] == "ok"
    assert failed["outcome"] == "error" and failed["problem_code"] == "missing"
    access = {
        r["request_id"] for r in records if r["event"] == "http.request.completed"
    }
    for record in (tool, prompt, resource, failed):
        assert record["request_id"] in access
        assert record["duration_ms"] >= 0
    assert "private-" not in output
