# 12. MCP

Install `fastapi-canon[mcp]` to expose services with your existing gates and errors.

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


@router.mcp.tool()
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

Each call to `portfolio_get_portfolio` at `/mcp` opens a request scope.
Injected parameters stay out of the schema. Set `Composition(prefix="/api/v1")`
to serve `/api/v1/mcp`.

`@router.mcp.resource("portfolio://{portfolio_id}")` and `@router.mcp.prompt()` declare resources
and prompts. The router namespace becomes part of each name, with `_` for dots.
Exposed names must be unique:

| On `Router(namespace="tasks.admin")` | Agents see |
| --- | --- |
| `@router.mcp.tool(name="count")` | `tasks_admin_count` |
| `@router.mcp.prompt(name="review")` | `tasks_admin_review` |
| `@router.mcp.resource("tasks://{task_id}")` | `tasks://tasks_admin/{task_id}` |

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
    mcp_mounts=[McpMount(server=skills, namespace="portfolio")],
)
```

A skills-aware client discovers `skill://portfolio/portfolio-review/SKILL.md` at
`/mcp`. Use the exposed tool name (`portfolio_get_portfolio`) in the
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


@router.mcp.tool()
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


@router.mcp.tool(task=True)
async def build_report(
    portfolio_id: str, service: Inject[PortfolioService]
) -> dict[str, str]:
    return await service.get(portfolio_id)


options = Mcp(extensions=(TasksExtension(),))
```

Clients poll the task handle. Each run has its own request scope. Serialization failures roll back transactions.

The worker runs inside your application. Use `TasksExtension(url="redis://...")`
to share the queue between replicas. A separate worker process cannot resolve
`Inject[T]`. A background tool cannot have gates, so declare it on a router
without `requires=`.

## Authentication

`requires=` on a router or an operation runs before every tool call, resource
read and prompt. Reuse [the gates](05-composition.md#access-gates) of your HTTP
and WebSocket routes. A shared gate can read the caller from `HTTPConnection`.

```python
router = Router(namespace="portfolio", prefix="/portfolios", requires=signed_in)


@router.mcp.tool(requires=accessible_portfolio)
async def rename_portfolio(
    portfolio_id: str, name: str, portfolio: Inject[Portfolio]
) -> str:
    return portfolio.rename(name)
```

- A gate reads tool arguments by name, the MCP request through `Header()`,
  `Cookie()`, `Depends(...)` or `HTTPConnection`, and services with `Inject[T]`.
- A failing gate returns its [declared error](#errors) on the call.
  Clients can list operations even when a gate denies access.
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

Include the mount path in your OAuth `base_url` or remote `resource_base_url`,
such as `https://example.org/api/mcp` for `Composition(prefix="/api")`.
Keep the provider's [discovery](https://gofastmcp.com/docs/deployment/http)
paths available. An existing `/.well-known/openid-configuration` route can
coexist with the provider's scoped OAuth metadata.

Mounted servers bypass router gates. Protect the endpoint to resolve
[`canon.mcp.W001`](23-checks-and-diagnostics.md#findings-and-coverage).
Use FastAPI for protected HTTP routes. FastMCP `@server.custom_route`
routes are public.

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


@router.mcp.tool(raises=[portfolio_missing])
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
- Catch `DeclaredMcpError` in middleware for all three and read `error` and `payload`.
- For an HTTP 4xx denial, read `http_401` or the corresponding `http_` code.
  MCP sends the status title without headers or custom HTTP details.
- Read [built-in errors](02-errors.md#built-in-errors) for invalid inputs and
  undeclared failures. Raise `fastmcp.exceptions.ToolError` for a public message.
- `Mcp(mask_error_details=True)` keeps internal exception text private. It
  refuses to start until every mounted server sets the option too.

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

## Good to know

- `Mcp(name="Agent API", path="/agent")` changes the endpoint's name and path.
- `Mcp(instructions=..., version=..., icons=..., website_url=...)` describes
  the endpoint to clients. Instructions of a mounted server are not sent.
- `Mcp(stateless_http=True)` for deployments without session affinity.
- `Mcp(cache_ttl_seconds=60)` lets clients cache lists and resource reads for a minute.
  Keep the default private scope for caller-specific data. Use `cache_scope="public"`
  only for shared results.
- For `Mcp(extensions=(extension,))`, override `ServerExtension.clone()` for
  objects that cannot be deep-copied.
- `Mcp(session_state_store=store)` shares `UserSession` state between replicas.

For longer work, open a fresh scope from the application container:

```python
from fastapi_canon.integrations.mcp import McpScope


async def refresh(container: AsyncContainer) -> None:
    async with McpScope(container)() as scoped:
        service = await scoped.get(PortfolioService)
        await service.get("p1")
```

---

Previous: [11. WebRTC](11-webrtc.md) · [Learning path](README.md) · Next: [13. Background](13-background.md)
