import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from typing import Annotated, Any

import pytest
from fastapi import FastAPI
from fastmcp.exceptions import ToolError
from fastmcp_tasks import TasksExtension
from mcp.types import TextContent
from pydantic import BaseModel, Field

from fastapi_canon import Error
from fastapi_canon.errors import ErrorConfigurationError
from fastapi_canon.integrations.mcp import DeclaredToolError, Inject, McpServer
from tests.integration.integrations.mcp.test_runtime import (
    Service,
    application,
    connected,
)


class SymbolRejected(Exception):
    def __init__(self, symbol: str) -> None:
        super().__init__(f"internal lookup of {symbol} failed")
        self.symbol = symbol


class SymbolDelisted(SymbolRejected):
    pass


class Hints(BaseModel):
    details: list[str]


def hints(error: SymbolRejected) -> Hints:
    return Hints(details=[f"{error.symbol} is not a valid symbol"])


symbol_rejected = Error(
    error=SymbolRejected, status=422, code="symbol_rejected", extensions=hints
)
REJECTED = {
    "code": "symbol_rejected",
    "detail": "Symbol rejected",
    "details": ["ACME is not a valid symbol"],
}


async def call(app: FastAPI, **arguments: Any) -> tuple[bool, str]:
    async with connected(app) as client:
        result = await client.call_tool(
            "portfolio_add", arguments, raise_on_error=False
        )
    (content,) = result.content
    assert isinstance(content, TextContent)
    return result.is_error, content.text


def adding(
    exception: Exception, *, raises: tuple[Error[Any], ...] = (symbol_rejected,)
) -> McpServer:
    server = McpServer("Portfolio", mask_error_details=True)

    @server.tool(raises=raises)
    async def add(service: Inject[Service]) -> str:
        raise exception

    return server


@pytest.mark.parametrize("task", [False, True])
async def test_declared_error_rolls_back_and_reaches_the_agent(task: bool) -> None:
    events: list[str] = []
    server = McpServer("Portfolio", mask_error_details=True)

    @server.tool(raises=[symbol_rejected], task=task)
    async def add(
        symbol: Annotated[str, Field(min_length=1)], service: Inject[Service]
    ) -> str:
        raise SymbolRejected(symbol)

    extensions = (TasksExtension(),) if task else ()
    app = application(server, events, extensions=extensions)
    is_error, text = await call(app, symbol="ACME")

    assert is_error
    assert json.loads(text) == REJECTED
    assert events == ["open", "rollback", "close"]


async def add_async() -> str:
    raise SymbolRejected("ACME")


def add_sync() -> str:
    raise SymbolRejected("ACME")


async def add_async_items() -> AsyncGenerator[str, None]:
    yield "first"
    raise SymbolRejected("ACME")


def add_awaitable() -> Awaitable[str]:
    return add_async()


def add_items() -> Generator[str, None, None]:
    yield "first"
    raise SymbolRejected("ACME")


@pytest.mark.parametrize(
    "function",
    [
        add_async,
        add_sync,
        add_awaitable,
        add_async_items,
        add_items,
    ],
)
async def test_every_kind_of_handler_is_mapped(function: Callable[..., Any]) -> None:
    server = McpServer("Portfolio")
    server.tool(function, name="add", raises=[symbol_rejected])

    is_error, text = await call(application(server, []))

    assert is_error
    assert json.loads(text) == REJECTED


async def test_server_errors_apply_to_tools_added_without_the_decorator() -> None:
    server = McpServer("Portfolio", raises=[symbol_rejected])
    server.add_tool(add_async)

    (tool,) = await server.list_tools()
    with pytest.raises(DeclaredToolError) as raised:
        await tool.run({})

    assert raised.value.error is symbol_rejected
    assert raised.value.payload == REJECTED
    assert isinstance(raised.value.__cause__, SymbolRejected)


async def test_tool_error_replaces_the_server_error_for_its_exception() -> None:
    unavailable = Error(
        error=SymbolRejected, status=503, code="market_data_unavailable"
    )
    server = McpServer("Portfolio", raises=[symbol_rejected])
    server.tool(add_async, name="add", raises=[unavailable])

    _, text = await call(application(server, []))

    assert json.loads(text)["code"] == "market_data_unavailable"


async def test_most_specific_declared_exception_wins() -> None:
    delisted = Error(error=SymbolDelisted, status=410, code="symbol_delisted")
    server = adding(SymbolDelisted("ACME"), raises=(symbol_rejected, delisted))

    _, text = await call(application(server, []))

    assert json.loads(text)["code"] == "symbol_delisted"


async def test_declared_detail_is_sent_instead_of_the_title() -> None:
    detailed = Error(
        error=SymbolRejected,
        status=422,
        code="symbol_rejected",
        detail="Choose another.",
    )
    server = adding(SymbolRejected("ACME"), raises=(detailed,))

    _, text = await call(application(server, []))

    assert json.loads(text) == {"code": "symbol_rejected", "detail": "Choose another."}


@pytest.mark.parametrize(
    ("exception", "expected"),
    [
        (LookupError("private"), "Error calling tool 'add'"),
        (ToolError("written for the agent"), "written for the agent"),
    ],
)
async def test_other_exceptions_keep_fastmcp_handling(
    exception: Exception, expected: str
) -> None:
    catch_all = Error(error=ToolError, status=500, code="tool_failed")
    server = adding(exception, raises=(symbol_rejected, catch_all))

    is_error, text = await call(application(server, []))

    assert is_error
    assert text == expected


async def test_invalid_arguments_are_not_a_declared_error() -> None:
    server = McpServer("Portfolio")

    @server.tool(raises=[Error(error=ValueError, status=422, code="invalid_value")])
    async def add(quantity: int) -> int:
        return quantity

    is_error, text = await call(application(server, []), quantity="many")

    assert is_error
    assert "invalid_value" not in text


async def test_raises_keeps_the_input_schema() -> None:
    server = McpServer("Portfolio")

    @server.tool(raises=[symbol_rejected])
    async def add(
        symbol: Annotated[str, Field(min_length=1)], service: Inject[Service]
    ) -> list[str]:
        return [symbol]

    async with connected(application(server, [])) as client:
        (tool,) = await client.list_tools()
        result = await client.call_tool("portfolio_add", {"symbol": "ACME"})

    assert tool.input_schema["properties"] == {
        "symbol": {"type": "string", "minLength": 1}
    }
    assert tool.output_schema is not None
    assert result.data == ["ACME"]


@pytest.mark.parametrize(
    "raises",
    [
        pytest.param(["symbol_rejected"], id="not-an-error"),
        pytest.param(
            [
                symbol_rejected,
                Error(error=SymbolRejected, status=409, code="symbol_conflict"),
            ],
            id="duplicate-exception",
        ),
    ],
)
def test_invalid_declarations_fail_at_registration(raises: list[Any]) -> None:
    with pytest.raises(ErrorConfigurationError, match="raises"):
        McpServer("Portfolio", raises=raises)
    with pytest.raises(ErrorConfigurationError, match="raises"):
        McpServer("Portfolio").tool(add_async, raises=raises)
