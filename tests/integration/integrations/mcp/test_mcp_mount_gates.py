from typing import Annotated

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp import FastMCP, Skill
from fastmcp.exceptions import McpError
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.skills.provider import SkillCatalogProvider
from fastmcp_tasks import TasksExtension

from fastapi_canon import (
    Application,
    Bearer,
    Feature,
    Inject,
    authenticated,
    gate,
    public,
)
from fastapi_canon.error import Unauthenticated
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations.mcp import Mcp, McpMount
from tests.fixtures.mcp import Service, Services, connected


class LoginRequired(Exception):
    pass


class User:
    def __init__(self, name: str) -> None:
        self.name = name


@authenticated(denied=Unauthenticated(LoginRequired))
async def signed_in(token: Annotated[str, Bearer()], service: Inject[Service]) -> User:
    return User(token)


@gate()
def admin(user: Inject[User]) -> bool:
    return user.name == "admin"


async def test_application_gate_guards_every_mount_call_but_allows_discovery() -> None:
    events: list[str] = []
    server = FastMCP("Files")

    @server.tool()
    def count() -> int:
        events.append("count")
        return 1

    @server.resource("files://index")
    def index() -> str:
        events.append("index")
        return "index"

    @server.resource("files://items/{name}")
    def item(name: str) -> str:
        events.append(name)
        return name

    @server.prompt()
    def summarize() -> str:
        events.append("prompt")
        return "Summarize"

    feature = Feature(
        name="files",
        providers=[lambda: Services(events)],
        integrations=[McpMount(server=server, namespace="files")],
    )
    app = Application(
        features=[feature], requires=signed_in, integrations=[Mcp()]
    ).build(FastAPI())

    async with connected(app) as client:
        assert [tool.name for tool in await client.list_tools()] == ["files_count"]
        assert [prompt.name for prompt in await client.list_prompts()] == [
            "files_summarize"
        ]
        assert len(await client.list_resources()) == 1
        assert len(await client.list_resource_templates()) == 1
        result = await client.call_tool("files_count", raise_on_error=False)
        assert result.is_error
        for uri in ("files://files/index", "files://files/items/one"):
            with pytest.raises(McpError, match=r"login_required"):
                await client.read_resource(uri)
        with pytest.raises(McpError, match=r"login_required"):
            await client.get_prompt("files_summarize")
    assert events == []

    async with connected(app, auth="ada") as client:
        await client.call_tool("files_count")
        await client.read_resource("files://files/index")
        await client.read_resource("files://files/items/one")
        await client.get_prompt("files_summarize")
    assert events == [
        item
        for name in ("count", "index", "one", "prompt")
        for item in ("open", name, "commit", "close")
    ]


@gate()
def closed() -> bool:
    return False


def tools() -> FastMCP:
    server = FastMCP("Files")

    @server.tool()
    async def count() -> int:
        return 1

    return server


async def test_mount_overrides_are_isolated_and_keep_endpoint_authentication() -> None:
    events: list[str] = []
    verifier = StaticTokenVerifier(
        tokens={name: {"client_id": name} for name in ("admin", "ada")}
    )
    feature = Feature(
        name="files",
        providers=[lambda: Services(events)],
        integrations=[
            McpMount(server=tools(), namespace="files", requires=signed_in & admin),
            McpMount(server=tools(), namespace="files_help", requires=public),
            McpMount(server=tools(), namespace="other"),
        ],
    )
    app = Application(
        features=[feature], requires=closed, integrations=[Mcp(auth=verifier)]
    ).build(FastAPI())

    with TestClient(app) as http:
        assert http.post("/mcp/", json={}).status_code == 401
    async with connected(app, auth="ada") as client:
        assert (await client.call_tool("files_help_count")).data == 1
        assert (await client.call_tool("files_count", raise_on_error=False)).is_error
    async with connected(app, auth="admin") as client:
        assert (await client.call_tool("files_count")).data == 1
        assert (await client.call_tool("other_count", raise_on_error=False)).is_error
    assert events == ["open", "rollback", "close", "open", "commit", "close"]


async def test_reusing_a_server_does_not_leak_the_gate_into_another_app() -> None:
    mount = McpMount(server=tools(), namespace="files")
    feature = Feature(name="files", integrations=[mount])
    protected = Application(features=[feature], integrations=[Mcp()], requires=closed)
    anonymous = Application(features=[feature], integrations=[Mcp()])

    async with connected(protected.build(FastAPI())) as client:
        assert (await client.call_tool("files_count", raise_on_error=False)).is_error
    async with connected(anonymous.build(FastAPI())) as client:
        assert (await client.call_tool("files_count")).data == 1


def test_mount_cannot_bind_operation_arguments() -> None:
    @gate()
    def accessible(file_id: int) -> bool:
        return file_id == 1

    mount = McpMount(server=tools(), namespace="files", requires=accessible)
    feature = Feature(name="files", integrations=[mount])
    composition = Application(features=[feature], integrations=[Mcp()])

    [issue] = composition.check(FastAPI()).issues
    assert "file_id" in issue.message
    with pytest.raises(ConfigurationError, match=r"McpMount.*file_id"):
        composition.build(FastAPI())


def test_gated_mount_rejects_background_tools() -> None:
    server = FastMCP("Files")

    @server.tool(task=True)
    async def export() -> str:
        return "done"

    mount = McpMount(server=server, namespace="files")
    feature = Feature(name="files", integrations=[mount])
    composition = Application(features=[feature], integrations=[Mcp()], requires=closed)
    with pytest.raises(ConfigurationError, match=r"export.*McpMount.*background"):
        composition.build(FastAPI())


def test_mount_checks_gate_services_before_startup() -> None:
    mount = McpMount(server=tools(), namespace="files", requires=signed_in)
    feature = Feature(name="files", integrations=[mount])
    composition = Application(features=[feature], integrations=[Mcp()])

    [issue] = composition.check(FastAPI()).issues
    assert issue.code == "canon.providers.E008"
    assert issue.locations[0] == "MCP files (mount)"
    with pytest.raises(ConfigurationError, match=r"mount.*Service"):
        composition.build(FastAPI())


async def test_late_background_tool_cannot_run_through_a_gated_mount() -> None:
    calls: list[str] = []
    server = tools()

    @gate()
    def allowed() -> bool:
        return True

    mount = McpMount(server=server, namespace="files", requires=allowed)
    feature = Feature(name="files", integrations=[mount])
    app = Application(
        features=[feature], integrations=[Mcp(extensions=(TasksExtension(),))]
    ).build(FastAPI())

    @server.tool(task=True)
    async def export() -> str:
        calls.append("export")
        return "done"

    async with connected(app) as client:
        result = await client.call_tool("files_export", raise_on_error=False)
        assert result.is_error
        assert (await client.call_tool("files_count")).data == 1
    assert calls == []


async def test_skill_catalog_is_discoverable_but_its_files_are_gated() -> None:
    skill = Skill(
        name="review", description="Review", instructions="Review the report."
    )
    server = FastMCP("Files", providers=[SkillCatalogProvider([skill])])
    mount = McpMount(server=server, namespace="files")
    feature = Feature(
        name="files", integrations=[mount], providers=[lambda: Services([])]
    )
    app = Application(
        features=[feature], integrations=[Mcp()], requires=signed_in
    ).build(FastAPI())

    async with connected(app, skills=True) as client:
        [entry] = await client.list_skills()
        with pytest.raises(McpError, match="login_required"):
            await client.read_resource(str(entry.uri))
    async with connected(app, auth="ada", skills=True) as client:
        retrieved = await client.read_skill(entry.uri)
        assert retrieved.files == skill.files
