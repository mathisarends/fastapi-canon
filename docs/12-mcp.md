# 12. MCP

Install `fastapi-canon[mcp]`.

## A tool

```python
from dishka import Provider, Scope, provide
from fastapi import FastAPI

from fastapi_canon import Application, Feature, Inject, Router
from fastapi_canon.integrations.mcp import Mcp


class PortfolioService:
    async def get(self, portfolio_id: str) -> dict[str, str]:
        return {"id": portfolio_id}


class PortfolioProvider(Provider):
    service = provide(PortfolioService, scope=Scope.REQUEST)


router = Router(namespace="portfolio", prefix="/portfolios")
mcp = router.mcp


@mcp.tool()
async def get_portfolio(
    portfolio_id: str,
    service: Inject[PortfolioService],
) -> dict[str, str]:
    """Load a portfolio."""
    return await service.get(portfolio_id)


portfolio_feature = Feature(
    name="portfolio",
    routers=[router],
    providers=[PortfolioProvider],
)

app = Application(name="maximus", features=[portfolio_feature], integrations=[Mcp()])
```

Agents call `portfolio_get_portfolio` at `/mcp`.

| On `Router(namespace="tasks.admin")` | Agents see |
| --- | --- |
| `@mcp.tool(name="count")` | `tasks_admin_count` |
| `@mcp.prompt(name="review")` | `tasks_admin_review` |
| `@mcp.resource("tasks://{task_id}")` | `tasks://tasks_admin/{task_id}` |

## Tool hints

```python
from mcp.types import ToolAnnotations


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
async def list_portfolios() -> list[str]: ...
```

Without [hints](https://modelcontextprotocol.io/specification/2025-11-25/schema#toolannotations),
clients assume destructive tools. Resources take `Annotations`.

## Request scopes

Each tool call, resource read, prompt, background task and confirmation round has its own
request scope. Dishka's `Scope.SESSION` also ends with the call.

| Parameter | Lifetime |
| --- | --- |
| `service: Inject[PortfolioService]` | Shared by gates and handler |
| `services: Inject[Scoped[PortfolioService]]` | One scope per `async with services.open()` block |
| `ctx: Context` | This FastMCP call |
| `session: UserSession` | Authenticated user state across calls |

[Short transactions](09-database.md#short-scopes-for-workers-and-streams) release the connection between reads.

```python
from fastapi_canon import Scoped


@mcp.tool()
async def load_portfolios(
    ids: list[str], services: Inject[Scoped[PortfolioService]]
) -> list[dict[str, str]]:
    portfolios = []
    for portfolio_id in ids:
        async with services.open() as service:
            portfolios.append(await service.get(portfolio_id))
    return portfolios
```

## Authentication

`requires=` runs before every tool call, resource read and prompt:

```python
router = Router(namespace="portfolio", prefix="/portfolios", requires=signed_in)
mcp = router.mcp


@mcp.tool(requires=accessible_portfolio)
async def rename_portfolio(
    portfolio_id: str, name: str, portfolio: Inject[Portfolio]
) -> str:
    return portfolio.rename(name)
```

[Gates](15-authentication.md) read tool arguments by name and the request through `Header()` or
`HTTPConnection`. Clients can still list operations that a gate denies.

To reject callers at the endpoint, pass a FastMCP provider with `Mcp(auth=...)` or build one
from your services:

```python
from abc import ABC, abstractmethod

from dishka import AsyncContainer
from fastmcp.server.auth import AccessToken, TokenVerifier


class TokenAuthentication(ABC):
    @abstractmethod
    async def user_for_token(self, token: str) -> str | None: ...


class PortfolioVerifier(TokenVerifier):
    def __init__(self, container: AsyncContainer) -> None:
        super().__init__()
        self.container = container

    async def verify_token(self, token: str) -> AccessToken | None:
        authentication = await self.container.get(TokenAuthentication)
        user_id = await authentication.user_for_token(token)
        if user_id is None:
            return None
        return AccessToken(token=token, client_id=user_id, scopes=[])


options = Mcp(auth_factory=PortfolioVerifier)
```

Include the mount path in the OAuth `base_url`, such as `https://example.org/api/mcp`.

## Errors

```python
from fastapi_canon.error import NotFound


class PortfolioMissing(Exception): ...


portfolio_missing = NotFound(PortfolioMissing)


@mcp.tool(raises=[portfolio_missing])
async def archive_portfolio(
    portfolio_id: str, service: Inject[PortfolioService]
) -> None: ...
```

The agent reads `{"code": "portfolio_missing", "detail": "Portfolio missing"}` and the request
scope rolls back. Raise FastMCP's `ToolError` for a one-off public message. In middleware,
catch `DeclaredMcpError`.

## Ship a skill with your tools

```python
from fastmcp import FastMCP, Skill
from fastmcp.skills.provider import SkillCatalogProvider

from fastapi_canon.integrations.mcp import McpMount

review = Skill.from_package("myapp.portfolio", "skills/portfolio-review")
skills = FastMCP("Portfolio", providers=[SkillCatalogProvider([review])])

portfolio_feature = Feature(
    name="portfolio",
    routers=[router],
    providers=[PortfolioProvider],
    integrations=[McpMount(server=skills, namespace="portfolio")],
)
```

Clients discover `skill://portfolio/portfolio-review/SKILL.md`.

| Mount declaration | Gate on calls, reads and prompts |
| --- | --- |
| `McpMount(server=skills, namespace="portfolio")` | Inherits `Application(requires=...)`. Router gates never apply. |
| `McpMount(..., requires=signed_in & admin)` | Replaces the application default |
| `McpMount(..., requires=public)` | Skips Canon gates. Endpoint authentication still applies. |

Mount gates accept request metadata and `Inject[T]`. Use `router.mcp` for argument checks,
handler injection or `raises=`.

## Ask the user

The client repeats the call with the answer, so change state only after it arrives:

```python
from fastmcp import Context
from fastmcp.exceptions import ToolError
from mcp.types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
)


@mcp.tool()
async def export_portfolio(
    portfolio_id: str, ctx: Context, service: Inject[PortfolioService]
) -> dict[str, str] | InputRequiredResult:
    if ctx.input_responses is None:
        question = ElicitRequestFormParams(
            message=f"Export {portfolio_id}?",
            requested_schema={
                "type": "object",
                "properties": {"confirmed": {"type": "boolean"}},
                "required": ["confirmed"],
            },
        )
        return InputRequiredResult(
            input_requests={"confirm": ElicitRequest(params=question)}
        )
    answer = ctx.input_responses["confirm"]
    if not isinstance(answer, ElicitResult) or answer.action != "accept":
        raise ToolError("Export declined")
    return await service.get(portfolio_id)
```

Replicas need a shared key:

```python
from mcp.server.request_state import RequestStateSecurity

options = Mcp(request_state_security=RequestStateSecurity(keys=[state_key]))
```

## Run long work in the background

Install `fastapi-canon[mcp-tasks]`. A background tool cannot have gates.

```python
from fastmcp_tasks import TasksExtension


@mcp.tool(task=True)
async def build_report(
    portfolio_id: str, service: Inject[PortfolioService]
) -> dict[str, str]:
    return await service.get(portfolio_id)


options = Mcp(extensions=(TasksExtension(),))
```

Use `TasksExtension(url="redis://...")` to share the queue between replicas.

## Middleware

```python
from fastmcp.server.middleware import Middleware


class ToolPolicy(Middleware):
    def __init__(self, container: AsyncContainer) -> None:
        self.container = container

    async def on_call_tool(self, context, call_next):
        policy = await self.container.get(PortfolioPolicy)
        await policy.check(context.message.name)
        return await call_next(context)


options = Mcp(middleware_factory=lambda container: [ToolPolicy(container)])
```

## Test a tool

```python
import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.utilities.asgi_transport import StreamingASGITransport


@asynccontextmanager
async def connected(app: FastAPI) -> AsyncIterator[Client]:
    transport = StreamableHttpTransport(
        "http://testserver/mcp",
        httpx_client_factory=lambda **options: httpx2.AsyncClient(
            transport=StreamingASGITransport(app), **options
        ),
    )
    async with app.router.lifespan_context(app), Client(transport) as client:
        yield client


async def test_get_portfolio() -> None:
    async with connected(app) as client:
        result = await client.call_tool(
            "portfolio_get_portfolio", {"portfolio_id": "p1"}
        )
    assert result.data == {"id": "p1"}
```

## Options

| Option on `Mcp` | Effect |
| --- | --- |
| `name=`, `path="/agent"` | Endpoint name and path |
| `instructions=`, `version=`, `icons=`, `website_url=` | Describe the endpoint |
| `stateless_http=True` | Deploy without session affinity |
| `cache_ttl_seconds=60` | Clients cache lists and reads |
| `cache_scope="public"` | Share cached results. Never for caller-specific data. |
| `mask_error_details=True` | Hide internal exception text. Mounted servers need it too. |
| `session_state_store=store` | Share `UserSession` between replicas |

---

Previous: [11. WebRTC](11-webrtc.md) · [Docs](README.md) · Next: [13. Background](13-background.md)
