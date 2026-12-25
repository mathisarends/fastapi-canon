# 12. MCP

Expose application services as tools for AI agents, with the Dishka services,
gates and errors your routes use. Install `fastapi-canon[mcp]`.

## A tool

```python
from dishka import Provider, Scope, provide
from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Inject, Router
from fastapi_canon.integrations.mcp import Mcp


class PortfolioService:
    async def get(self, portfolio_id: str) -> dict[str, str]:
        return {"id": portfolio_id}


class PortfolioProvider(Provider):
    service = provide(PortfolioService, scope=Scope.REQUEST)


router = Router(namespace="portfolio", prefix="/portfolios")
mcp = router.mcp


@mcp.tool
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

app = Composition(
    features=[portfolio_feature],
    mcp=Mcp(),
).build(FastAPI(title="Maximus"))
```

Agents see one endpoint at `/mcp` with the tool `portfolio_get_portfolio`;
injected parameters are hidden from the input schema. Each call gets its own
request scope. The endpoint opens only when the composition enables `Mcp()`.
`Composition(prefix="/api/v1")` moves it to `/api/v1/mcp`.

`@mcp.resource("portfolio://{portfolio_id}")` and `@mcp.prompt` declare resources
and prompts. The router namespace becomes part of each name, with `_` for dots.
Exposed names must be unique:

| On `Router(namespace="tasks.admin")` | Agents see |
| --- | --- |
| `@mcp.tool("count")` | `tasks_admin_count` |
| `@mcp.prompt("review")` | `tasks_admin_review` |
| `@mcp.resource("tasks://{task_id}")` | `tasks://tasks_admin/{task_id}` |

## Ship a skill with your tools

Mount a FastMCP server that carries a skill provider. Load a skill shipped as
Python package data with `Skill.from_package()`.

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
    mcp=[McpMount(server=skills, namespace="portfolio")],
)
```

A skills-aware client discovers `skill://portfolio/portfolio-review/SKILL.md` at
`/mcp`. Use the mounted tool name (`portfolio_get_portfolio`) in the
instructions. For an on-disk skill, use `Skill.from_directory(...)`. For a
caller-specific catalog, override `SkillCatalogProvider.load_skills()`. See
[Skills over MCP](https://gofastmcp.com/docs/servers/skills).

`McpMount` mounts any `FastMCP` server the same way. Its tools use FastMCP's own
dependencies, without router gates, errors or `Inject[T]`.

## Ask the user

Return an `InputRequiredResult` to ask a question. The client repeats the call
with the answer.

```python
from fastmcp import Context
from fastmcp.exceptions import ToolError
from mcp.types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
)


@mcp.tool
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

Every round runs the tool from the top in a fresh request scope, so change
state only after the answer arrives. Carry small values between rounds in
`request_state`. Replicas need the same server name and a shared key:

```python
from mcp.server.request_state import RequestStateSecurity

options = Mcp(request_state_security=RequestStateSecurity(keys=[state_key]))
```

## Run long work in the background

Install `fastapi-canon[mcp-tasks]`, mark the tool and register FastMCP's tasks
extension.

```python
from fastmcp_tasks import TasksExtension


@mcp.tool(task=True)
async def build_report(
    portfolio_id: str, service: Inject[PortfolioService]
) -> dict[str, str]:
    return await service.get(portfolio_id)


options = Mcp(extensions=(TasksExtension(),))
```

The client gets a task handle at once and polls for the result. Every run has
its own request scope. If the result cannot be serialized, request transactions
roll back.

The worker runs inside your application. Use `TasksExtension(url="redis://...")`
to share the queue between replicas. A separate worker process cannot resolve
`Inject[T]`. A background tool cannot have gates, so declare it on a router
without `requires=`.

## Authentication

`requires=` on a router or an operation runs before every tool call, resource
read and prompt. Reuse [the gates](05-composition.md#access-gates) of your HTTP
routes:

```python
router = Router(namespace="portfolio", prefix="/portfolios", requires=signed_in)
mcp = router.mcp


@mcp.tool(requires=accessible_portfolio)
async def rename_portfolio(
    portfolio_id: str, name: str, portfolio: Inject[Portfolio]
) -> str:
    return portfolio.rename(name)
```

- A gate reads tool arguments by name, the MCP request through `Header()`,
  `Cookie()`, `Depends(...)` or `HTTPConnection`, and services with `Inject[T]`.
- A failing gate answers the call with its [declared error](#errors), not with
  an HTTP status. Gates do not filter listings.
- Canon rejects router `dependencies=` above MCP operations. Use `requires=`.

To reject callers at the endpoint, pass a FastMCP auth provider with
`Mcp(auth=...)`, or build one from your services:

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

Gates do not cover mounted servers. Canon warns with
[`canon.mcp.W001`](23-checks-and-diagnostics.md#findings-and-coverage) when the
root router has gates, a feature mounts a server and MCP has no authentication.
Routes added with FastMCP's `@server.custom_route` are always public. Use a
FastAPI route instead.

## Middleware

Run the same FastMCP middleware for every operation. It sees the names
clients use, such as `portfolio_get_portfolio`:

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

`PortfolioPolicy` is your own APP-scoped service; raise FastMCP's `ToolError` to
reject a call. The factory is synchronous. Use `Mcp(middleware=...)` for
middleware without Dishka services.

## Errors

Declare the errors an operation may raise:

```python
from fastapi_canon import Error


class PortfolioMissing(Exception): ...


portfolio_missing = Error(error=PortfolioMissing, status=404, code="portfolio_missing")


@mcp.tool(raises=[portfolio_missing])
async def archive_portfolio(
    portfolio_id: str, service: Inject[PortfolioService]
) -> None: ...
```

When the tool raises `PortfolioMissing`, its request scope rolls back and the
agent reads `{"code": "portfolio_missing", "detail": "Portfolio missing"}` plus
the error's extensions. `detail` falls back to the title.

- [`check errors`](07-error-checking.md#transports) reports failures missing
  from `raises=`.
- Operations inherit `raises=` from their routers. The nearest declaration for
  an exception wins.
- Resources and prompts report the same payload as their error message.
- Middleware catches `DeclaredToolError` and reads `payload`.
- Everything undeclared keeps FastMCP's handling. Raise
  `fastmcp.exceptions.ToolError` for one-off messages.
- `Mcp(mask_error_details=True)` keeps internal exception text private. It
  refuses to start until every mounted server sets the option too.

## Test a tool

Connect FastMCP's client to the app in memory. The helper starts the lifespan
and serves `/mcp` without a network.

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

## Good to know

- `Mcp(name="Agent API", path="/agent")` changes the server name and path.
- `Mcp(instructions=..., version=..., icons=..., website_url=...)` describes
  the server to clients. Instructions of a mounted server are not sent.
- `Mcp(stateless_http=True)` for deployments without session affinity.
- `Mcp(cache_ttl=60)` lets clients cache lists and resource reads for a minute;
  `cache_scope="public"` shares them between callers.
- `Mcp(extensions=(extension,))` registers FastMCP extensions for all mounted
  tools. Canon clones each extension for the app. Override
  `ServerExtension.clone()` if the extension holds objects that cannot be
  deep-copied.
- `Mcp(session_state_store=store)` shares `UserSession` state between replicas.
- Work that outlives a request enters its own scope with `McpScope`.

---

Previous: [11. WebRTC](11-webrtc.md) · [Learning path](README.md) · Next: [13. Background](13-background.md)
