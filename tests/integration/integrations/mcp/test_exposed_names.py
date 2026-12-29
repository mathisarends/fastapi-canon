from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastmcp import FastMCP

from fastapi_canon import Composition, Feature, Router, public
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations import Mcp, McpMount
from tests.fixtures.mcp import connected


async def answer() -> str:
    return "done"


async def answer_for(key: str) -> str:
    return key


def composition(*routers: Router, mount: McpMount | None = None) -> Composition:
    mounts = [] if mount is None else [mount]
    feature = Feature(name="tasks", routers=routers, mcp_mounts=mounts)
    return Composition(features=[feature], mcp=Mcp())


def declare_tools(admin: Router, tasks: Router) -> None:
    admin.mcp.tool(name="count")(answer)
    tasks.mcp.tool(name="admin_count")(answer)


def declare_prompts(admin: Router, tasks: Router) -> None:
    admin.mcp.prompt(name="count")(answer)
    tasks.mcp.prompt(name="admin_count")(answer)


def declare_resources(admin: Router, tasks: Router) -> None:
    admin.mcp.resource("data://count")(answer)
    tasks.mcp.resource("data://count")(answer)


def declare_templates(admin: Router, tasks: Router) -> None:
    admin.mcp.resource("data://{key}")(answer_for)
    tasks.mcp.resource("data://{key}")(answer_for)


@pytest.mark.parametrize(
    ("declare", "namespace", "exposed", "names"),
    [
        (declare_tools, "tasks", "tool 'tasks_admin_count'", ("count", "admin_count")),
        (
            declare_prompts,
            "tasks",
            "prompt 'tasks_admin_count'",
            ("count", "admin_count"),
        ),
        (
            declare_resources,
            "tasks_admin",
            "resource 'data://tasks_admin/count'",
            ("data://count", "data://count"),
        ),
        (
            declare_templates,
            "tasks_admin",
            "resource 'data://tasks_admin/{key}'",
            ("data://{key}", "data://{key}"),
        ),
    ],
)
def test_routers_cannot_expose_one_name_twice(
    declare: Callable[[Router, Router], None],
    namespace: str,
    exposed: str,
    names: tuple[str, str],
) -> None:
    admin = Router(namespace="tasks.admin", requires=public)
    tasks = Router(namespace=namespace, requires=public)
    declare(admin, tasks)
    app = FastAPI()
    declared = composition(admin, tasks)

    [issue] = declared.check(app).issues

    locations = (
        f"{names[0]!r} on Router(namespace='tasks.admin')",
        f"{names[1]!r} on Router(namespace={namespace!r})",
    )
    assert issue.code == "canon.mcp.E004"
    assert issue.message == f"Duplicate MCP {exposed}: {' and '.join(locations)}"
    assert "Router(namespace=)" in issue.hint
    assert (issue.feature_names, issue.locations) == (("tasks",), locations)
    with pytest.raises(FeatureConfigurationError, match="Duplicate MCP"):
        declared.build(app)


def test_a_router_cannot_repeat_an_operation_name() -> None:
    router = Router(requires=public, namespace="tasks")
    router.mcp.tool(name="count")(answer)
    router.mcp.tool(name="count")(answer)

    with pytest.raises(
        FeatureConfigurationError,
        match=r"canon\.mcp\.E004: Duplicate MCP tool 'count' on Router",
    ):
        composition(router).build(FastAPI())


def test_a_router_cannot_repeat_the_tool_of_a_mounted_server() -> None:
    router = Router(requires=public, namespace="tasks")
    router.mcp.tool(name="admin_count")(answer)
    server = FastMCP("Admin")
    server.tool(answer, name="count")

    with pytest.raises(
        FeatureConfigurationError,
        match=r"'count' on McpMount\(namespace='tasks_admin'\)",
    ):
        composition(
            router, mount=McpMount(server=server, namespace="tasks_admin")
        ).build(FastAPI())


async def test_a_disabled_mounted_tool_does_not_occupy_its_name() -> None:
    router = Router(requires=public, namespace="tasks")
    router.mcp.tool(name="admin_count")(answer)
    server = FastMCP("Admin")
    server.tool(answer, name="count")
    server.disable(names={"count"})
    mount = McpMount(server=server, namespace="tasks_admin")

    async with connected(composition(router, mount=mount).build(FastAPI())) as client:
        tools = await client.list_tools()

    assert [tool.name for tool in tools] == ["tasks_admin_count"]
