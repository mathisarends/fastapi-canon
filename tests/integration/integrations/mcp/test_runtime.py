import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from dishka import AsyncContainer, Provider, Scope, provide
from fastapi import FastAPI
from fastmcp import Context, FastMCP, Skill
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.extensions import ServerExtension
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.server.sessions import UserSession
from fastmcp.skills.provider import SkillCatalogProvider
from fastmcp.utilities.asgi_transport import StreamingASGITransport
from fastmcp_tasks import TasksExtension
from key_value.aio.stores.memory import MemoryStore
from mcp import MCPError
from mcp.server.request_state import RequestStateSecurity
from mcp.types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    Icon,
    InputRequiredResult,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from fastapi_canon import Application, Error, Feature, Inject, Router, Scoped
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.mcp import Mcp, McpMount
from tests.fixtures.lifetimes import cancelling
from tests.fixtures.mcp import Service, Services, application, connected


def confirming_router(*, background: bool = False) -> Router:
    router = Router(namespace="portfolio")

    @router.mcp.tool(task=background)
    async def sell(
        position: str, ctx: Context, service: Inject[Service]
    ) -> str | InputRequiredResult:
        if ctx.input_responses is None:
            question = ElicitRequestFormParams(
                message=f"Sell {position}?",
                requested_schema={
                    "type": "object",
                    "properties": {"confirmed": {"type": "boolean"}},
                    "required": ["confirmed"],
                },
            )
            return InputRequiredResult(
                input_requests={"confirm": ElicitRequest(params=question)},
                request_state=service.identifier,
            )
        answer = ctx.input_responses["confirm"]
        assert isinstance(answer, ElicitResult)
        return f"{answer.action} asked={ctx.request_state} sold={service.identifier}"

    return router


@pytest.mark.parametrize("background", [False, True])
async def test_tool_asks_the_user_with_a_fresh_request_scope_per_round(
    background: bool,
) -> None:
    events: list[str] = []
    router = confirming_router(background=background)
    extensions = (TasksExtension(),) if background else ()
    app = application(router, events, extensions=extensions)

    async with connected(app, answers={"confirmed": True}) as client:
        result = await client.call_tool("portfolio_sell", {"position": "ACME"})

    assert result.data == "accept asked=/mcp:0 sold=/mcp:1"
    assert events == ["open", "commit", "close"] * 2


async def test_replicas_continue_a_question_with_a_shared_state_key() -> None:
    security = RequestStateSecurity(keys=["k" * 32])
    asked: list[str] = []
    answered: list[str] = []
    first = application(
        confirming_router(), asked, "/a", request_state_security=security
    )
    second = application(
        confirming_router(), answered, "/a", request_state_security=security
    )

    async with (
        second.router.lifespan_context(second),
        connected(first, "/a", answers={"confirmed": True}, peer=second) as client,
    ):
        result = await client.call_tool("portfolio_sell", {"position": "ACME"})

    assert result.data == "accept asked=/a:0 sold=/a:0"
    assert asked == answered == ["open", "commit", "close"]


async def test_replicas_without_a_shared_state_key_reject_the_answer() -> None:
    answered: list[str] = []
    first = application(confirming_router(), [])
    second = application(confirming_router(), answered)

    async with (
        second.router.lifespan_context(second),
        connected(first, answers={"confirmed": True}, peer=second) as client,
    ):
        with pytest.raises(MCPError):
            await client.call_tool("portfolio_sell", {"position": "ACME"})

    assert answered == []


async def test_mount_serves_skill_catalog_alongside_router_tools() -> None:
    review = Skill(
        name="review",
        description="Review a portfolio",
        instructions="Call portfolio_holdings and use the criteria in checks.md.",
        files={"checks.md": "Check asset allocation."},
    )
    skills = FastMCP("Portfolio", providers=[SkillCatalogProvider([review])])
    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def holdings() -> list[str]:
        return ["equities"]

    feature = Feature(
        name="portfolio",
        routers=[router],
        integrations=[McpMount(server=skills, namespace="portfolio")],
    )
    app = Application(features=[feature], integrations=[Mcp()]).build(FastAPI())

    async with connected(app, skills=True) as client:
        entries = await client.list_skills()
        (entry,) = entries
        assert str(entry.uri) == "skill://portfolio/review/SKILL.md"
        retrieved = await client.read_skill(entry.uri)
        assert retrieved.files == review.files
        result = await client.call_tool("portfolio_holdings")
        assert result.data == ["equities"]


@pytest.mark.parametrize("scope", [None, "private", "public"])
async def test_cache_hint_reaches_the_mounted_tool_list(scope: str | None) -> None:
    app = application(FastMCP("Portfolio"), [], cache_ttl_seconds=60, cache_scope=scope)

    async with connected(app) as client:
        listing = await client.list_tools_mcp()

    assert (listing.ttl_ms, listing.cache_scope) == (60_000, scope or "private")


async def test_server_metadata_reaches_the_client() -> None:
    icon = Icon(src="https://example.com/icon.png")
    app = application(
        FastMCP("Portfolio", instructions="Feature instructions"),
        [],
        instructions="Manage a portfolio.",
        version="1.4.0",
        icons=[icon],
        website_url="https://example.com",
    )

    async with connected(app) as client:
        info = client.server_info
        instructions = client.instructions

    assert info is not None
    assert instructions == "Manage a portfolio."
    assert (info.name, info.version) == ("Maximus", "1.4.0")
    assert info.icons == [icon]
    assert info.website_url == "https://example.com"


async def test_extension_serves_the_endpoint_and_its_router_tools() -> None:
    events: list[str] = []

    class Audit(ServerExtension):
        identifier = "com.example/audit"

        @asynccontextmanager
        async def lifespan(self) -> AsyncIterator[None]:
            events.append(f"{self.server.name} started")
            yield
            events.append(f"{self.server.name} stopped")

        async def intercept_tool_call(
            self, params: Any, context: Any, call_next: Any
        ) -> Any:
            events.append(f"{self.server.name} {params.name}")
            return await call_next()

    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def holdings() -> list[str]:
        return ["equities"]

    feature = Feature(name="portfolio", routers=[router])
    composition = Application(
        features=[feature], integrations=[Mcp(extensions=(Audit(),))]
    )
    first = composition.build(FastAPI(title="first"))
    second = composition.build(FastAPI(title="second"))
    async with connected(first) as first_client, connected(second) as second_client:
        for client in (first_client, second_client):
            capabilities = client.server_capabilities
            assert capabilities is not None
            assert "com.example/audit" in (capabilities.extensions or {})
            result = await client.call_tool("portfolio_holdings")
            assert result.data == ["equities"]

    assert events == [
        "first started",
        "second started",
        "first portfolio_holdings",
        "second portfolio_holdings",
        "second stopped",
        "first stopped",
    ]


def test_duplicate_extensions_fail_before_adding_routes() -> None:
    class Audit(ServerExtension):
        identifier = "com.example/audit"

    router = Router()

    @router.get("/holdings")
    async def holdings() -> list[str]:
        return ["equities"]

    feature = Feature(name="portfolio", routers=[router])
    options = Mcp(extensions=(Audit(), Audit()))
    composition = Application(features=[feature], integrations=[options])
    app = FastAPI()

    report = composition.check(app)
    assert [issue.code for issue in report.issues] == ["canon.mcp.E003"]
    with pytest.raises(
        FeatureConfigurationError, match="Could not configure MCP extension"
    ):
        composition.build(app)
    assert app.openapi()["paths"] == {}


@pytest.mark.parametrize(
    ("dataset", "outcome"), [("q3", "commit"), ("missing", "rollback")]
)
async def test_background_task_runs_in_its_own_request_scope(
    dataset: str, outcome: str
) -> None:
    events: list[str] = []
    router = Router(namespace="portfolio")

    @router.mcp.tool(task=True)
    async def report(dataset: str, ctx: Context, service: Inject[Service]) -> str:
        if dataset == "missing":
            raise ToolError("No such dataset")
        return f"{dataset} background={ctx.is_background_task}"

    app = application(router, events, extensions=(TasksExtension(),))
    async with connected(app) as client:
        result = await client.call_tool(
            "portfolio_report", {"dataset": dataset}, raise_on_error=False
        )

    assert result.is_error == (outcome == "rollback")
    assert result.is_error or result.data == "q3 background=True"
    assert events == ["open", outcome, "close"]


async def test_replicas_share_user_sessions_through_the_session_state_store() -> None:
    store = MemoryStore()

    def replica() -> FastAPI:
        router = Router(namespace="portfolio")

        @router.mcp.tool()
        async def remember(
            fact: str, session: UserSession, service: Inject[Service]
        ) -> str:
            await session.set("fact", fact)
            return service.identifier

        @router.mcp.tool()
        async def recall(session: UserSession) -> str:
            return str(await session.get("fact"))

        tokens = {"secret": {"client_id": "test", "scopes": []}}
        return application(
            router,
            [],
            auth=StaticTokenVerifier(tokens=tokens),
            session_state_store=store,
        )

    first, second = replica(), replica()
    async with (
        second.router.lifespan_context(second),
        connected(first, auth="secret", peer=second) as client,
    ):
        await client.call_tool("portfolio_remember", {"fact": "prefers bonds"})
        recalled = await client.call_tool("portfolio_recall")

    assert recalled.data == "prefers bonds"


async def test_schema_and_shared_request_scope() -> None:
    events: list[str] = []
    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def get(
        portfolio_id: str, first: Inject[Service], second: Inject[Service]
    ) -> str:
        assert first is second
        return portfolio_id + first.identifier

    async with connected(application(router, events)) as client:
        tools = await client.list_tools()
        assert [tool.name for tool in tools] == ["portfolio_get"]
        assert tools[0].input_schema["required"] == ["portfolio_id"]
        assert set(tools[0].input_schema["properties"]) == {"portfolio_id"}
        result = await client.call_tool("portfolio_get", {"portfolio_id": "p1"})
        assert result.data.startswith("p1")
    assert events == ["open", "commit", "close"]


@pytest.mark.parametrize("stateless", [False, True])
@pytest.mark.parametrize("scope", [Scope.APP, Scope.SESSION, Scope.REQUEST])
async def test_calls_from_one_client_share_only_app_services(
    stateless: bool, scope: Scope
) -> None:
    class Resource:
        pass

    calls: list[Resource] = []
    provider = Provider(scope=scope)
    provider.provide(Resource)
    router = Router()

    @router.mcp.tool()
    async def identify(resource: Inject[Resource]) -> None:
        calls.append(resource)

    feature = Feature(name="resources", routers=[router], providers=[provider])
    app = Application(
        features=[feature], integrations=[Mcp(stateless_http=stateless)]
    ).build(FastAPI())
    async with connected(app) as client:
        await client.call_tool("identify")
        await client.call_tool("identify")

    first, second = calls
    assert (first is second) == (scope is Scope.APP)


async def test_concurrent_calls_have_independent_scopes() -> None:
    events: list[str] = []
    router = Router(namespace="portfolio")

    @router.mcp.tool(name="identify")
    async def identify_caller(service: Inject[Service]) -> str:
        await asyncio.sleep(0)
        return service.identifier

    async with connected(application(router, events)) as client:
        async with asyncio.timeout(5):
            results = await asyncio.gather(
                *(client.call_tool("portfolio_identify") for _ in range(4))
            )
        assert len({result.data for result in results}) == 4
    assert events.count("open") == events.count("close") == 4


async def test_handler_failure_rolls_back_before_mcp_error() -> None:
    events: list[str] = []
    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def fail(service: Inject[Service]) -> str:
        raise ValueError(service.identifier)

    async with connected(application(router, events)) as client:
        result = await client.call_tool("portfolio_fail", raise_on_error=False)
        assert result.is_error
    assert events == ["open", "rollback", "close"]


async def test_same_router_can_serve_independent_apps() -> None:
    events_a: list[str] = []
    events_b: list[str] = []
    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def identify(service: Inject[Service]) -> str:
        return service.identifier

    async with (
        connected(application(router, events_a)) as a,
        connected(application(router, events_b, "/agent"), "/agent") as b,
    ):
        first = await a.call_tool("portfolio_identify")
        second = await b.call_tool("portfolio_identify")
        assert first.data != second.data
    assert events_a == events_b == ["open", "commit", "close"]


async def test_resources_and_prompts_use_dishka() -> None:
    events: list[str] = []
    router = Router(namespace="portfolio")

    @router.mcp.resource("portfolio://current")
    async def current(service: Inject[Service]) -> str:
        return service.identifier

    @router.mcp.prompt()
    async def describe(service: Inject[Service]) -> str:
        return "Portfolio " + service.identifier

    async with connected(application(router, events)) as client:
        resources = await client.read_resource("portfolio://portfolio/current")
        prompt = await client.get_prompt("portfolio_describe")
        assert len(resources) == 1
        assert len(prompt.messages) == 1
    assert events.count("open") == events.count("close") == 2


def test_mounts_require_explicit_composition_options() -> None:
    feature = Feature(
        name="portfolio",
        integrations=[McpMount(server=FastMCP("Portfolio"), namespace="portfolio")],
    )
    with pytest.raises(FeatureConfigurationError, match="Add Mcp"):
        Application(features=[feature]).build(FastAPI())


def test_duplicate_namespaces_are_rejected() -> None:
    feature = Feature(
        name="portfolio",
        integrations=[
            McpMount(server=FastMCP("First"), namespace="portfolio"),
            McpMount(server=FastMCP("Second"), namespace="portfolio"),
        ],
    )
    with pytest.raises(FeatureConfigurationError, match="Mount each MCP server once"):
        Application(features=[feature], integrations=[Mcp()]).build(FastAPI())


async def test_native_fastmcp_tools_need_no_providers() -> None:
    server = FastMCP("Native")

    @server.tool
    async def greet(name: str) -> str:
        return "Hello " + name

    feature = Feature(
        name="native",
        integrations=[McpMount(server=server, namespace="native")],
    )
    app = Application(features=[feature], integrations=[Mcp()]).build(FastAPI())
    async with connected(app) as client:
        result = await client.call_tool("native_greet", {"name": "Canon"})
        assert result.data == "Hello Canon"


async def test_mcp_lifespan_runs_once_inside_container_lifetime() -> None:
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(server: FastMCP) -> AsyncIterator[None]:
        events.append("startup")
        yield
        events.append("shutdown")

    server = FastMCP("Portfolio", lifespan=lifespan)
    async with connected(application(server, events)) as client:
        assert await client.list_tools() == []
        assert events == ["startup"]
    assert events == ["startup", "shutdown"]


async def test_composition_is_idempotent_with_mcp() -> None:
    feature = Feature(
        name="native",
        integrations=[McpMount(server=FastMCP("Native"), namespace="native")],
    )
    composition = Application(features=[feature], integrations=[Mcp()])
    app = composition.build(FastAPI())
    assert composition.build(app) is app
    assert [getattr(route, "path", None) for route in app.routes].count("/mcp") == 1
    with pytest.raises(FeatureConfigurationError, match="different composition"):
        Application(features=[feature], integrations=[Mcp(path="/other")]).build(app)


@pytest.mark.parametrize("background", [False, True])
async def test_response_serialization_failure_rolls_back(background: bool) -> None:
    events: list[str] = []
    missing_service = Error(error=LookupError, status=404, code="service_missing")
    router = Router(namespace="portfolio", raises=[missing_service])

    @router.mcp.tool(task=background)
    async def invalid(service: Inject[Service]) -> dict[str, object]:
        return {"invalid": service}

    extensions = (TasksExtension(),) if background else ()
    async with connected(application(router, events, extensions=extensions)) as client:
        result = await client.call_tool("portfolio_invalid", raise_on_error=False)
        assert result.is_error
    assert events == ["open", "rollback", "close"]


async def test_cancelled_handler_closes_scope() -> None:
    events: list[str] = []
    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def cancelled(service: Inject[Service]) -> str:
        assert service.identifier
        raise asyncio.CancelledError

    async with connected(application(router, events)) as client:
        with pytest.raises(MCPError, match="Server returned an error response"):
            async with asyncio.timeout(0.5):
                await client.call_tool("portfolio_cancelled")
    assert events == ["open", "rollback", "close"]


async def test_shared_database_transactions_commit_and_rollback() -> None:
    class Store:
        def __init__(self, session: AsyncSession) -> None:
            self.session = session

    class StoreProvider(Provider):
        @provide(scope=Scope.REQUEST)
        def store(self, session: AsyncSession) -> Store:
            return Store(session)

    router = Router(namespace="store")

    async def insert(value: int, store: Inject[Store]) -> int:
        await store.session.execute(
            text("INSERT INTO entries VALUES (:value)"), {"value": value}
        )
        if value < 0:
            raise ValueError("negative")
        return value

    router.mcp.tool()(insert)
    database = Database(url="sqlite:///:memory:")
    feature = Feature(name="store", routers=[router], providers=[StoreProvider])
    app = Application(
        features=[feature],
        integrations=[database, Mcp()],
    ).build(FastAPI())
    async with connected(app) as client:
        engine = await app.state.dishka_container.get(AsyncEngine)
        async with engine.begin() as connection:
            await connection.execute(text("CREATE TABLE entries (value INTEGER)"))
        success = await client.call_tool("store_insert", {"value": 7})
        failure = await client.call_tool(
            "store_insert", {"value": -1}, raise_on_error=False
        )
        assert success.data == 7
        assert failure.is_error
        async with engine.connect() as connection:
            rows = await connection.execute(text("SELECT value FROM entries"))
            assert list(rows.scalars()) == [7]


def test_child_http_auth_is_rejected_instead_of_silently_ignored() -> None:
    server = FastMCP(
        "Protected",
        auth=StaticTokenVerifier(
            tokens={"secret": {"client_id": "test", "scopes": []}}
        ),
    )
    feature = Feature(
        name="protected",
        integrations=[McpMount(server=server, namespace="protected")],
    )
    with pytest.raises(FeatureConfigurationError, match="Mcp"):
        Application(features=[feature], integrations=[Mcp()]).build(FastAPI())


async def test_root_http_auth_rejects_unauthenticated_requests() -> None:
    auth = StaticTokenVerifier(tokens={"secret": {"client_id": "test", "scopes": []}})
    app = Application(integrations=[Mcp(auth=auth)]).build(FastAPI())
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=StreamingASGITransport(app), base_url="http://testserver"
        ) as client,
    ):
        response = await client.post(
            "/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
        assert response.status_code == 401


async def test_runtime_factories_borrow_each_app_container_without_opening_resources() -> (  # noqa: C901 -- one scenario with shared setup
    None
):
    events: list[str] = []

    class Identity:
        def __init__(self, name: str) -> None:
            self.name = name

    class Identities(Provider):
        def __init__(self, name: str) -> None:
            super().__init__()
            self.name = name

        @provide(scope=Scope.APP)
        async def identity(self) -> AsyncIterator[Identity]:
            events.append("open:" + self.name)
            yield Identity(self.name)
            events.append("close:" + self.name)

    class Verifier(TokenVerifier):
        def __init__(self, container: AsyncContainer) -> None:
            super().__init__()
            self.container = container

        async def verify_token(self, token: str) -> AccessToken | None:
            identity = await self.container.get(Identity)
            if token != identity.name:
                return None
            return AccessToken(token=token, client_id=identity.name, scopes=[])

    class Observe(Middleware):
        def __init__(self, container: AsyncContainer) -> None:
            self.container = container

        async def on_call_tool(
            self, context: MiddlewareContext[Any], call_next: Any
        ) -> Any:
            identity = await self.container.get(Identity)
            events.append("call:" + identity.name)
            return await call_next(context)

    router = Router(namespace="identity")

    @router.mcp.tool()
    async def identify(identity: Inject[Identity]) -> str:
        return identity.name

    options = Mcp(
        auth_factory=Verifier, middleware_factory=lambda container: [Observe(container)]
    )

    def make_app(name: str) -> FastAPI:
        feature = Feature(
            name="identity",
            routers=[router],
            providers=[lambda: Identities(name)],
        )
        composition = Application(features=[feature], integrations=[options])
        app = FastAPI()
        assert not composition.check(app).has_errors
        return composition.build(app)

    first, second = make_app("first"), make_app("second")
    assert events == []

    async with connected(first, auth="first") as client:
        assert (await client.call_tool("identity_identify")).data == "first"
    async with connected(second, auth="second") as client:
        assert (await client.call_tool("identity_identify")).data == "second"
    assert events == [
        "open:first",
        "call:first",
        "close:first",
        "open:second",
        "call:second",
        "close:second",
    ]


@pytest.mark.parametrize("parameter", ["auth_factory", "middleware_factory"])
def test_invalid_runtime_factory_result_fails_before_app_mutation(
    parameter: str,
) -> None:
    feature = Feature(name="services", providers=[lambda: Services([])])
    options = Mcp(**{parameter: lambda container: object()})  # type: ignore[arg-type]  # Exercise invalid factory output.
    composition = Application(features=[feature], integrations=[options])
    app = FastAPI()
    routes = tuple(app.routes)

    report = composition.check(app)

    assert "canon.mcp.E002" in [issue.code for issue in report.issues]
    with pytest.raises(FeatureConfigurationError, match=parameter):
        composition.build(app)
    assert tuple(app.routes) == routes


def test_runtime_factory_requires_an_app_container() -> None:
    composition = Application(
        integrations=[Mcp(middleware_factory=lambda container: [])]
    )

    with pytest.raises(
        FeatureConfigurationError, match="requires features with Dishka providers"
    ):
        composition.build(FastAPI())


@pytest.mark.parametrize("background", [False, True])
async def test_nested_service_scopes_close_before_the_tool_request(
    background: bool,
) -> None:
    events: list[str] = []
    router = Router(namespace="portfolio")

    @router.mcp.tool(task=background)
    async def identify(
        service: Inject[Service], services: Inject[Scoped[Service]]
    ) -> str:
        async with services.open() as outer:
            assert outer is not service
            async with services.open() as inner:
                assert inner is not outer and inner is not service
            assert events == ["open", "open", "open", "commit", "close"]
        return service.identifier

    extensions = (TasksExtension(),) if background else ()
    async with connected(application(router, events, extensions=extensions)) as client:
        result = await client.call_tool("portfolio_identify")
    assert result.data == "/mcp:0"
    assert events == ["open"] * 3 + ["commit", "close"] * 3


async def test_shielded_tool_keeps_its_scope_after_waiter_cancellation() -> None:
    events: list[str] = []
    router = Router(namespace="portfolio")
    started, finish = asyncio.Event(), asyncio.Event()

    @router.mcp.tool()
    async def identify(service: Inject[Service]) -> str:
        started.set()
        async with asyncio.timeout(5):
            await finish.wait()
        assert events == ["open"]
        return service.identifier

    async with connected(application(router, events)) as client:
        task = asyncio.create_task(client.call_tool("portfolio_identify"))

        async def wait_for_result() -> None:
            await asyncio.shield(task)

        waiter = asyncio.create_task(wait_for_result())
        async with cancelling(task, waiter), asyncio.timeout(5):
            await started.wait()
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            assert not task.done()
            finish.set()
            assert (await task).data == "/mcp:0"
    assert events == ["open", "commit", "close"]


async def test_tool_can_open_a_fresh_service_scope_after_rollback() -> None:
    events: list[str] = []
    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def retry(services: Inject[Scoped[Service]]) -> str:
        with pytest.raises(ValueError, match="operation rejected"):
            async with services.open():
                raise ValueError("operation rejected")
        assert events == ["open", "rollback", "close"]
        async with services.open() as service:
            return service.identifier

    async with connected(application(router, events)) as client:
        result = await client.call_tool("portfolio_retry")
    assert result.data == "/mcp:1"
    assert events == ["open", "rollback", "close", "open", "commit", "close"]


@pytest.mark.parametrize("stateless", [False, True])
async def test_http_session_mode_is_explicitly_configurable(stateless: bool) -> None:
    app = Application(integrations=[Mcp(stateless_http=stateless)]).build(FastAPI())
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=StreamingASGITransport(app), base_url="http://testserver"
        ) as client,
    ):
        response = await client.post(
            "/mcp/",
            headers={"Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
        )

    assert response.status_code == 200
    assert bool(response.headers.get("mcp-session-id")) is not stateless


async def test_root_middleware_wraps_operations_before_dependency_cleanup() -> None:
    events: list[str] = []

    class Recording(Middleware):
        def __init__(self, name: str) -> None:
            self.name = name

        async def on_call_tool(
            self, context: MiddlewareContext[Any], call_next: Any
        ) -> Any:
            events.append(self.name + ".before")
            result = await call_next(context)
            events.append(self.name + ".after")
            return result

    router = Router(namespace="portfolio")

    @router.mcp.tool()
    async def identify(service: Inject[Service]) -> str:
        events.append("handler")
        return service.identifier

    feature = Feature(
        name="portfolio",
        routers=[router],
        providers=[lambda: Services(events)],
    )
    app = Application(
        features=[feature],
        integrations=[Mcp(middleware=(Recording("root"),))],
    ).build(FastAPI())

    async with connected(app) as client:
        assert (await client.call_tool("portfolio_identify")).data
    assert events == [
        "root.before",
        "open",
        "handler",
        "root.after",
        "commit",
        "close",
    ]


@pytest.mark.parametrize("masked", [False, True])
async def test_root_masks_forwarded_execution_failures_when_requested(
    masked: bool,
) -> None:
    class Failure(Middleware):
        async def on_call_tool(
            self, context: MiddlewareContext[Any], call_next: Any
        ) -> Any:
            raise RuntimeError("private-operation-detail")

    server = FastMCP("Native", middleware=[Failure()], mask_error_details=True)

    @server.tool
    async def greet() -> str:
        return "hello"

    app = Application(
        features=[
            Feature(
                name="native",
                integrations=[McpMount(server=server, namespace="native")],
            )
        ],
        integrations=[Mcp(mask_error_details=masked)],
    ).build(FastAPI())

    async with connected(app) as client:
        result = await client.call_tool("native_greet", raise_on_error=False)
    assert result.is_error
    assert ("private-operation-detail" in str(result.content)) is not masked


def test_masking_endpoint_rejects_a_server_that_exposes_error_details() -> None:
    app = FastAPI()
    composition = Application(
        features=[
            Feature(
                name="portfolio",
                integrations=[
                    McpMount(
                        server=FastMCP("Masked", mask_error_details=True),
                        namespace="masked",
                    ),
                    McpMount(server=FastMCP("Portfolio"), namespace="portfolio"),
                ],
            )
        ],
        integrations=[Mcp(mask_error_details=True)],
    )

    with pytest.raises(FeatureConfigurationError, match="mounted server 'Portfolio'"):
        composition.build(app)


async def test_late_tool_registration_cannot_expose_a_duplicate_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = FastMCP("First"), FastMCP("Second")

    @first.tool(name="b_c")
    async def one() -> str:
        return "first"

    feature = Feature(
        name="collision",
        integrations=[
            McpMount(server=first, namespace="a"),
            McpMount(server=second, namespace="a_b"),
        ],
    )
    app = Application(features=[feature], integrations=[Mcp()]).build(FastAPI())

    @second.tool(name="c")
    async def two() -> str:
        return "second"

    async with connected(app) as client:
        with pytest.raises(MCPError, match="Internal server error"):
            await client.list_tools()
    assert "Duplicate MCP component 'tool:a_b_c@'" in caplog.text


async def test_late_prompt_registration_cannot_expose_a_duplicate_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = FastMCP("First"), FastMCP("Second")

    @first.prompt(name="b_c")
    async def one() -> str:
        return "first"

    feature = Feature(
        name="collision",
        integrations=[
            McpMount(server=first, namespace="a"),
            McpMount(server=second, namespace="a_b"),
        ],
    )
    app = Application(features=[feature], integrations=[Mcp()]).build(FastAPI())

    @second.prompt(name="c")
    async def two() -> str:
        return "second"

    async with connected(app) as client:
        with pytest.raises(MCPError, match="Internal server error"):
            await client.list_prompts()
    assert "Duplicate MCP component 'prompt:a_b_c@'" in caplog.text


async def test_distinct_versions_of_a_public_tool_name_remain_supported() -> None:
    first, second = FastMCP("First"), FastMCP("Second")

    @first.tool(name="b_c", version="1")
    async def one() -> str:
        return "first"

    @second.tool(name="c", version="2")
    async def two() -> str:
        return "second"

    feature = Feature(
        name="versions",
        integrations=[
            McpMount(server=first, namespace="a"),
            McpMount(server=second, namespace="a_b"),
        ],
    )
    app = Application(features=[feature], integrations=[Mcp()]).build(FastAPI())

    async with connected(app) as client:
        assert [tool.name for tool in await client.list_tools()] == ["a_b_c"]
        assert (await client.call_tool("a_b_c")).data == "second"


async def test_late_tool_registration_cannot_introduce_an_ambiguous_call() -> None:
    first, second = FastMCP("First"), FastMCP("Second")
    calls: list[str] = []

    @first.tool(name="b_c")
    async def one() -> str:
        calls.append("first")
        return "first"

    feature = Feature(
        name="dynamic",
        integrations=[
            McpMount(server=first, namespace="a"),
            McpMount(server=second, namespace="a_b"),
        ],
    )
    app = Application(features=[feature], integrations=[Mcp()]).build(FastAPI())

    async with connected(app) as client:
        assert [tool.name for tool in await client.list_tools()] == ["a_b_c"]

        @second.tool(name="c")
        async def two() -> str:
            calls.append("second")
            return "second"

        with pytest.raises(MCPError, match="Internal server error"):
            await client.call_tool("a_b_c", raise_on_error=False)
    assert calls == []
