import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from typing import Annotated, Any

import pytest
from fastapi import FastAPI
from fastmcp.exceptions import McpError, PromptError, ResourceError, ToolError
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp_tasks import TasksExtension
from mcp.types import TextContent
from pydantic import BaseModel, ByteSize, Field

from fastapi_canon import Error, Inject, Router
from fastapi_canon.errors import ErrorConfigurationError
from fastapi_canon.integrations.mcp import DeclaredMcpError
from tests.fixtures.mcp import Service, application, connected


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


def masked(router: Router, **settings: Any) -> FastAPI:
    return application(router, [], mask_error_details=True, **settings)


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
) -> Router:
    router = Router(namespace="portfolio")

    @router.mcp.tool(raises=raises)
    async def add(service: Inject[Service]) -> str:
        raise exception

    return router


@pytest.mark.parametrize("task", [False, True])
async def test_declared_error_rolls_back_and_reaches_the_agent(task: bool) -> None:
    events: list[str] = []
    router = Router(namespace="portfolio")

    @router.mcp.tool(raises=[symbol_rejected], task=task)
    async def add(
        symbol: Annotated[str, Field(min_length=1)], service: Inject[Service]
    ) -> str:
        raise SymbolRejected(symbol)

    extensions = (TasksExtension(),) if task else ()
    app = application(router, events, extensions=extensions, mask_error_details=True)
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
    router = Router(namespace="portfolio")
    router.mcp.tool(name="add", raises=[symbol_rejected])(function)

    is_error, text = await call(masked(router))

    assert is_error
    assert json.loads(text) == REJECTED


async def test_middleware_reads_the_declared_error_of_a_router() -> None:
    failures: list[DeclaredMcpError] = []

    class Observe(Middleware):
        async def on_call_tool(
            self, context: MiddlewareContext[Any], call_next: Any
        ) -> Any:
            try:
                return await call_next(context)
            except DeclaredMcpError as failure:
                failures.append(failure)
                raise

        on_read_resource = on_call_tool
        on_get_prompt = on_call_tool

    router = Router(namespace="portfolio", raises=[symbol_rejected])
    router.mcp.tool(name="add")(add_async)
    router.mcp.resource("portfolio://report")(add_async)
    router.mcp.prompt(name="review")(add_async)

    async with connected(masked(router, middleware=(Observe(),))) as client:
        result = await client.call_tool("portfolio_add", raise_on_error=False)
        assert result.is_error
        with pytest.raises(McpError):
            await client.read_resource("portfolio://portfolio/report")
        with pytest.raises(McpError):
            await client.get_prompt("portfolio_review")

    assert len(failures) == 3
    for failure in failures:
        assert failure.error is symbol_rejected
        assert failure.payload == REJECTED
        assert isinstance(failure.__cause__, SymbolRejected)


async def test_tool_error_replaces_the_router_error_for_its_exception() -> None:
    unavailable = Error(
        error=SymbolRejected, status=503, code="market_data_unavailable"
    )
    router = Router(namespace="portfolio", raises=[symbol_rejected])
    router.mcp.tool(name="add", raises=[unavailable])(add_async)

    _, text = await call(masked(router))

    assert json.loads(text)["code"] == "market_data_unavailable"


def route_above_tool(tools: Router, routes: Router) -> None:
    @routes.post("/symbols", raises=[symbol_rejected])
    @tools.mcp.tool()
    async def add() -> str:
        raise SymbolRejected("ACME")


def tool_above_route(tools: Router, routes: Router) -> None:
    @tools.mcp.tool()
    @routes.post("/symbols", raises=[symbol_rejected])
    async def add() -> str:
        raise SymbolRejected("ACME")


def tool_on_event_stream(tools: Router, routes: Router) -> None:
    @routes.sse.get("/symbols", raises=[symbol_rejected])
    @tools.mcp.tool()
    async def add() -> AsyncGenerator[str, None]:
        yield "first"
        raise SymbolRejected("ACME")


@pytest.mark.parametrize(
    "declare", [route_above_tool, tool_above_route, tool_on_event_stream]
)
@pytest.mark.parametrize("shared", [True, False], ids=["same-router", "other-router"])
async def test_tool_takes_the_errors_written_on_a_route_of_its_handler(
    declare: Callable[[Router, Router], None], shared: bool
) -> None:
    tools = Router(namespace="portfolio")
    routes = tools if shared else Router()
    declare(tools, routes)
    source = tools if shared else Router(include=[tools, routes])

    is_error, text = await call(masked(source))

    assert is_error
    assert json.loads(text) == REJECTED


async def test_tool_error_replaces_the_route_error_for_its_exception() -> None:
    unavailable = Error(
        error=SymbolRejected, status=503, code="market_data_unavailable"
    )
    router = Router(namespace="portfolio")

    @router.post("/symbols", raises=[symbol_rejected])
    @router.mcp.tool(raises=[unavailable])
    async def add() -> str:
        raise SymbolRejected("ACME")

    _, text = await call(masked(router))

    assert json.loads(text)["code"] == "market_data_unavailable"


async def test_most_specific_declared_exception_wins() -> None:
    delisted = Error(error=SymbolDelisted, status=410, code="symbol_delisted")
    router = adding(SymbolDelisted("ACME"), raises=(symbol_rejected, delisted))

    _, text = await call(masked(router))

    assert json.loads(text)["code"] == "symbol_delisted"


async def test_declared_detail_is_sent_instead_of_the_title() -> None:
    detailed = Error(
        error=SymbolRejected,
        status=422,
        code="symbol_rejected",
        detail="Choose another.",
    )
    router = adding(SymbolRejected("ACME"), raises=(detailed,))

    _, text = await call(masked(router))

    assert json.loads(text) == {"code": "symbol_rejected", "detail": "Choose another."}


@pytest.mark.parametrize(
    ("exception", "expected"),
    [
        (
            LookupError("private"),
            json.dumps({"code": "internal_error", "detail": "Internal server error"}),
        ),
        (ToolError("written for the agent"), "written for the agent"),
    ],
)
async def test_native_tool_errors_pass_through_and_unknown_errors_are_safe(
    exception: Exception, expected: str
) -> None:
    catch_all = Error(error=ToolError, status=500, code="tool_failed")
    router = adding(exception, raises=(symbol_rejected, catch_all))

    is_error, text = await call(masked(router))

    assert is_error
    assert text == expected


async def test_invalid_arguments_are_not_a_declared_error() -> None:
    router = Router(namespace="portfolio")

    @router.mcp.tool(raises=[Error(error=ValueError, status=422, code="invalid_value")])
    async def add(quantity: int) -> int:
        return quantity

    is_error, text = await call(masked(router), quantity="many")

    assert is_error
    assert json.loads(text)["code"] == "validation_error"
    assert json.loads(text)["issues"] == [
        {
            "code": "invalid_integer",
            "path": ["arguments", "quantity"],
            "message": "Expected an integer",
        }
    ]
    assert "many" not in text


async def test_rejected_arguments_name_the_limit_and_hide_filled_in_texts() -> None:
    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def add(quantity: Annotated[int, Field(gt=0)], size: ByteSize) -> int:
        return quantity + size

    _, text = await call(masked(router), quantity=0, size="1secret")

    assert json.loads(text)["issues"] == [
        {
            "path": ["arguments", "quantity"],
            "code": "too_small",
            "message": "Value too small",
            "limit": 0,
            "exclusive": True,
        },
        {
            "path": ["arguments", "size"],
            "code": "invalid_value",
            "message": "Invalid value",
        },
    ]


async def test_undeclared_failure_on_a_tool_without_gates_has_a_safe_code() -> None:
    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def add() -> str:
        raise RuntimeError("private-input")

    is_error, text = await call(application(router, []))
    assert is_error
    assert "private-input" not in text
    assert json.loads(text)["code"] == "internal_error"


async def test_prompt_and_resource_inputs_have_safe_validation_issues() -> None:
    router = Router(namespace="portfolio")

    @router.mcp.prompt()
    async def review(quantity: int) -> str:
        return str(quantity)

    @router.mcp.resource("portfolio://{quantity}")
    async def report(quantity: int) -> str:
        return str(quantity)

    async with connected(masked(router)) as client:
        with pytest.raises(McpError) as prompt:
            await client.get_prompt("portfolio_review", {"quantity": "private-input"})
        with pytest.raises(McpError) as resource:
            await client.read_resource("portfolio://portfolio/private-input")

    for failure in (prompt, resource):
        text = str(failure.value)
        assert "private-input" not in text
        payload = json.loads(text)
        assert payload["code"] == "validation_error"
        assert payload["issues"][0]["path"][0] == "arguments"


async def test_conversion_errors_from_handlers_keep_their_public_meaning() -> None:
    router = Router(namespace="portfolio")

    @router.mcp.prompt()
    async def review(quantity: int) -> str:
        raise PromptError("Explicit prompt failure") from ValueError("private-input")

    @router.mcp.resource("portfolio://{quantity}")
    def report(quantity: int) -> str:
        raise ResourceError("Explicit resource failure") from ValueError(
            "private-input"
        )

    async with connected(masked(router)) as client:
        with pytest.raises(McpError, match="Explicit prompt failure"):
            await client.get_prompt("portfolio_review", {"quantity": "1"})
        with pytest.raises(McpError, match="Explicit resource failure"):
            await client.read_resource("portfolio://portfolio/1")


async def test_raises_keeps_the_input_schema() -> None:
    router = Router(namespace="portfolio")

    @router.mcp.tool(raises=[symbol_rejected])
    async def add(
        symbol: Annotated[str, Field(min_length=1)], service: Inject[Service]
    ) -> list[str]:
        return [symbol]

    async with connected(application(router, [])) as client:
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
        Router(namespace="portfolio").mcp.tool(raises=raises)


async def test_union_paths_use_only_wire_keys_and_indices() -> None:
    class PrivateOwner(BaseModel):
        account_number: int = Field(alias="list[id]")

    class PrivateTeam(BaseModel):
        team_id: int

    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def add(owners: list[PrivateOwner | PrivateTeam]) -> str:
        pytest.fail("invalid inputs should not reach the handler")

    is_error, text = await call(masked(router), owners=[{"list[id]": "sensitive"}])
    assert is_error
    payload = json.loads(text)
    assert payload["code"] == "validation_error"
    assert {tuple(i["path"]) for i in payload["issues"]} == {
        ("arguments", "owners", 0, "list[id]"),
        ("arguments", "owners", 0, "team_id"),
    }
    assert "Private" not in text
    assert "sensitive" not in text
