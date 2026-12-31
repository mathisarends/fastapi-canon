import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Any

import pytest
from dishka import Provider, Scope, provide
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.testclient import TestClient
from fastmcp import Context
from fastmcp.exceptions import McpError
from fastmcp_tasks import TasksExtension
from mcp.types import Annotations, TextContent, ToolAnnotations
from starlette.requests import HTTPConnection

from fastapi_canon import (
    Application,
    Error,
    Feature,
    Inject,
    Router,
    Scoped,
    authenticated,
    gate,
)
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integrations.mcp import Mcp
from tests.fixtures.mcp import connected


@dataclass(frozen=True)
class User:
    name: str


@dataclass(frozen=True)
class Project:
    identifier: int
    owner: str


class Unauthenticated(Exception):
    pass


class ProjectMissing(Exception):
    pass


class AccessDenied(Exception):
    pass


login_required = Error(error=Unauthenticated, status=401, code="login_required")
project_missing = Error(error=ProjectMissing, status=404, code="project_missing")
access_denied = Error(error=AccessDenied, status=403, code="access_denied")


class Verifier:
    def verify(self, token: str) -> User:
        if token not in {"ada", "bob"}:
            raise Unauthenticated
        return User(token)


class Projects:
    def __init__(self, user: User) -> None:
        self._user = user

    def accessible(self, project_id: int) -> Project:
        if project_id != 1:
            raise ProjectMissing
        if self._user.name != "ada":
            raise AccessDenied
        return Project(1, "ada")


class Services(Provider):
    verifier = provide(Verifier, scope=Scope.APP)
    projects = provide(Projects, scope=Scope.REQUEST)


bearer = HTTPBearer(auto_error=False)


@authenticated(denied=login_required)
async def signed_in(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    verifier: Inject[Verifier],
) -> User:
    if credentials is None:
        raise Unauthenticated
    return verifier.verify(credentials.credentials)


@gate(requires=signed_in, raises=[project_missing, access_denied])
async def accessible_project(project_id: int, projects: Inject[Projects]) -> Project:
    return projects.accessible(project_id)


@gate()
def is_ada(user: Inject[User]) -> bool:
    return user.name == "ada"


def projects_router() -> Router:
    router = Router(namespace="projects", prefix="/projects", requires=signed_in)
    mcp = router.mcp

    @router.get("/{project_id}", requires=accessible_project)
    async def read(project_id: int, project: Inject[Project]) -> Project:
        return project

    @mcp.tool(requires=accessible_project)
    async def inspect(
        project_id: int, project: Inject[Project], user: Inject[User]
    ) -> str:
        return f"{project.owner}:{user.name}:{project_id}"

    @mcp.tool()
    async def whoami(user: Inject[User]) -> str:
        return user.name

    @mcp.tool(name="rename", requires=is_ada)
    async def rename_project(title: str) -> str:
        return title

    @mcp.resource("projects://{project_id}", requires=accessible_project)
    async def summary(project_id: int, project: Inject[Project]) -> str:
        return project.owner

    @mcp.prompt(requires=is_ada)
    async def review() -> str:
        return "Review the projects"

    return router


def application(
    *routers: Router, providers: Sequence[type[Provider]] = (Services,), **settings: Any
) -> FastAPI:
    feature = Feature(name="projects", routers=routers, providers=providers)
    options = Mcp(mask_error_details=True)
    composition = Application(features=[feature], integrations=[options], **settings)
    return composition.build(FastAPI(title="Workspace"))


async def call(
    app: FastAPI, tool: str, *, auth: str | None = "ada", **arguments: Any
) -> tuple[bool, str]:
    async with connected(app, auth=auth) as client:
        result = await client.call_tool(tool, arguments, raise_on_error=False)
    (content,) = result.content
    assert isinstance(content, TextContent)
    return result.is_error, content.text


async def test_operations_carry_the_namespace_of_their_router() -> None:
    app = application(projects_router())

    async with connected(app) as client:
        tools = sorted(tool.name for tool in await client.list_tools())
        templates = [
            item.uri_template for item in await client.list_resource_templates()
        ]
        prompts = [prompt.name for prompt in await client.list_prompts()]

    assert tools == ["projects_inspect", "projects_rename", "projects_whoami"]
    assert templates == ["projects://projects/{project_id}"]
    assert prompts == ["projects_review"]


async def test_annotations_reach_the_agent() -> None:
    router = Router(namespace="projects")
    reads = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    important = Annotations(audience=["assistant"], priority=1.0)

    @router.mcp.tool(annotations=reads)
    async def count() -> int:
        return 1

    @router.mcp.resource("projects://all", annotations=important)
    async def overview() -> str:
        return "projects"

    async with connected(application(router, providers=())) as agent:
        (tool,) = await agent.list_tools()
        (resource,) = await agent.list_resources()
    assert tool.annotations == reads
    assert resource.annotations == important


async def test_gates_hide_their_inputs_and_supplied_values_from_the_agent() -> None:
    app = application(projects_router())

    async with connected(app) as client:
        schemas = {tool.name: tool.input_schema for tool in await client.list_tools()}

    assert list(schemas["projects_inspect"]["properties"]) == ["project_id"]
    assert schemas["projects_whoami"]["properties"] == {}


async def test_tool_receives_the_values_of_router_and_operation_gates() -> None:
    app = application(projects_router())

    assert await call(app, "projects_inspect", project_id=1) == (False, "ada:ada:1")


async def test_short_scopes_keep_the_tool_gates_and_stay_out_of_its_schema() -> None:
    @dataclass(frozen=True, slots=True)
    class Read:
        user: User
        project: Project
        projects: Projects

        async def __call__(self) -> str:
            return f"{self.user.name}:{self.project.identifier}"

    class Readers(Provider):
        read = provide(Read, scope=Scope.REQUEST)

    router = Router(namespace="projects", requires=signed_in)

    @router.mcp.tool(requires=accessible_project)
    async def lookup(
        project_id: int,
        projects: Inject[Projects],
        readers: Inject[Scoped[Read]],
    ) -> str:
        async with readers.open() as reader:
            assert reader.projects is not projects
            assert reader.project.identifier == project_id
            return await reader()

    app = application(router, providers=(Services, Readers))
    async with connected(app, auth="ada") as client:
        [tool] = await client.list_tools()
        assert list(tool.input_schema["properties"]) == ["project_id"]
        result = await client.call_tool("projects_lookup", {"project_id": 1})
    assert result.data == "ada:1"


async def test_one_membership_gate_protects_http_websocket_and_mcp() -> None:
    @authenticated(denied=login_required)
    def caller(connection: HTTPConnection, verifier: Inject[Verifier]) -> User:
        token = connection.headers.get("authorization", "").removeprefix("Bearer ")
        return verifier.verify(token)

    @gate(requires=caller, raises=[access_denied])
    def project_member(project_id: int, user: Inject[User]) -> Project:
        if project_id != 42 or user.name != "ada":
            raise AccessDenied
        return Project(project_id, user.name)

    router = Router(namespace="projects", requires=caller)

    @router.get("/projects/{project_id}", requires=project_member)
    @router.ws.method(name="read", requires=project_member)
    @router.mcp.tool(name="lookup", requires=project_member)
    async def get(project_id: int, project: Inject[Project]) -> str:
        return f"{project.owner}:{project.identifier}"

    app = application(router)
    with TestClient(app, headers={"Authorization": "Bearer ada"}) as client:
        denied = client.get("/projects/7")
        assert denied.status_code == 403
        assert denied.json()["code"] == "access_denied"
        assert client.get("/projects/42").json() == "ada:42"
        with client.websocket_connect("/ws") as socket:
            for project_id in (7, 42):
                socket.send_json(
                    {
                        "id": project_id,
                        "jsonrpc": "2.0",
                        "method": "projects.read",
                        "params": {"project_id": project_id},
                    }
                )
                reply = socket.receive_json()
                if project_id == 7:
                    assert reply["error"]["data"]["problem"]["code"] == "access_denied"
                else:
                    assert reply["result"] == "ada:42"

    async with connected(app, auth="ada") as agent:
        assert [item.name for item in await agent.list_tools()] == ["projects_lookup"]
        rejected = await agent.call_tool(
            "projects_lookup", {"project_id": 7}, raise_on_error=False
        )
        assert rejected.is_error
        (failure,) = rejected.content
        assert isinstance(failure, TextContent)
        assert json.loads(failure.text)["code"] == "access_denied"
        granted = await agent.call_tool("projects_lookup", {"project_id": 42})
        assert granted.data == "ada:42"


async def test_one_gate_protects_the_route_and_the_tool() -> None:
    app = application(projects_router())

    with TestClient(app) as http:
        status = http.get("/projects/1").status_code
    failed, text = await call(app, "projects_inspect", auth=None, project_id=1)

    assert status == 401
    assert failed
    assert json.loads(text) == {"code": "login_required", "detail": "Login required"}


@pytest.mark.parametrize(
    ("user", "project_id", "code"),
    [("bob", 1, "access_denied"), ("ada", 2, "project_missing")],
)
async def test_gate_errors_reach_the_agent_as_declared(
    user: str, project_id: int, code: str
) -> None:
    app = application(projects_router())

    failed, text = await call(app, "projects_inspect", auth=user, project_id=project_id)

    assert failed
    assert json.loads(text)["code"] == code


async def test_denied_gate_reports_forbidden() -> None:
    app = application(projects_router())

    failed, text = await call(app, "projects_rename", auth="bob", title="Next")

    assert failed
    assert json.loads(text)["code"] == "forbidden"
    assert await call(app, "projects_rename", title="Next") == (False, "Next")


async def test_resource_runs_its_gates() -> None:
    app = application(projects_router())

    async with connected(app, auth="ada") as client:
        (content,) = await client.read_resource("projects://projects/1")
    async with connected(app, auth="bob") as client:
        with pytest.raises(McpError) as denied:
            await client.read_resource("projects://projects/1")

    assert getattr(content, "text", None) == "ada"
    assert json.loads(str(denied.value))["code"] == "access_denied"


async def test_prompt_runs_its_gates() -> None:
    app = application(projects_router())

    async with connected(app, auth="ada") as client:
        prompt = await client.get_prompt("projects_review")
    async with connected(app, auth="bob") as client:
        with pytest.raises(McpError) as denied:
            await client.get_prompt("projects_review")

    assert getattr(prompt.messages[0].content, "text", None) == "Review the projects"
    assert json.loads(str(denied.value))["code"] == "forbidden"


async def test_operations_inherit_the_gates_of_including_routers() -> None:
    tools = Router(namespace="reports.daily")

    @tools.mcp.tool()
    async def owner(user: Inject[User]) -> str:
        return user.name

    api = Router(requires=signed_in, include=[tools])
    app = application(api)

    assert await call(app, "reports_daily_owner", auth="bob") == (False, "bob")
    failed, text = await call(app, "reports_daily_owner", auth=None)
    assert failed
    assert json.loads(text)["code"] == "login_required"


async def test_operations_inherit_the_gates_of_the_root_router() -> None:
    tools = Router()

    @tools.mcp.tool()
    async def owner(user: Inject[User]) -> str:
        return user.name

    app = application(tools, router_factory=lambda: Router(requires=signed_in))

    assert await call(app, "owner") == (False, "ada")
    failed, _ = await call(app, "owner", auth=None)
    assert failed


async def test_operation_error_wins_over_the_router_error_for_one_exception() -> None:
    conflict = Error(error=ProjectMissing, status=409, code="project_archived")
    router = Router(namespace="projects", raises=[project_missing])

    @router.mcp.tool(raises=[conflict])
    async def archive() -> None:
        raise ProjectMissing

    @router.mcp.tool()
    async def restore() -> None:
        raise ProjectMissing

    app = application(router, providers=())

    assert json.loads((await call(app, "projects_archive"))[1])["code"] == (
        "project_archived"
    )
    assert json.loads((await call(app, "projects_restore"))[1])["code"] == (
        "project_missing"
    )


async def test_gate_override_replaces_the_gate_for_tools() -> None:
    feature = Feature(
        name="projects", routers=[projects_router()], providers=[Services]
    )
    composition = Application(features=[feature], integrations=[Mcp()])
    app = composition.override(signed_in.returning(User("ada"))).build(FastAPI())

    assert await call(app, "projects_whoami", auth=None) == (False, "ada")


async def test_gates_run_without_providers() -> None:
    @authenticated(denied=login_required)
    def visitor(connection: HTTPConnection) -> User:
        return User(connection.headers.get("x-user", "guest"))

    router = Router(requires=visitor)

    @router.mcp.tool()
    async def greet(user: Inject[User]) -> str:
        return user.name

    feature = Feature(name="visitors", routers=[router])
    app = Application(features=[feature], integrations=[Mcp()]).build(FastAPI())

    assert await call(app, "greet") == (False, "guest")


async def test_gate_input_missing_from_the_request_is_reported() -> None:
    @gate()
    def tenant_known(x_tenant: Annotated[str, Header()]) -> bool:
        return bool(x_tenant)

    router = Router()

    @router.mcp.tool(requires=tenant_known)
    async def tenants() -> str:
        return "ok"

    app = application(router, providers=())

    failed, text = await call(app, "tenants")

    assert failed
    assert json.loads(text)["code"] == "validation_error"
    assert json.loads(text)["issues"] == [
        {
            "code": "required",
            "message": "Field required",
            "path": ["header", "x-tenant"],
        }
    ]


async def test_gate_contributes_a_tool_argument() -> None:
    router = Router()

    @router.mcp.tool(requires=accessible_project)
    async def inspect(name: str, project: Inject[Project]) -> str:
        return f"{project.identifier}:{name}"

    app = application(router)
    async with connected(app) as client:
        (tool,) = await client.list_tools()
        assert set(tool.input_schema["properties"]) == {"name", "project_id"}
    assert await call(app, "inspect", project_id=1, name="demo") == (False, "1:demo")
    failed, text = await call(app, "inspect", project_id=2, name="demo")
    assert failed
    assert json.loads(text)["code"] == "project_missing"


def test_gate_input_needs_the_type_of_the_argument() -> None:
    router = Router()

    @router.mcp.tool(requires=accessible_project)
    async def inspect(project_id: str) -> str:
        return project_id

    with pytest.raises(ConfigurationError, match="reads 'project_id' as int"):
        application(router)


async def test_background_tool_without_gates_runs() -> None:
    router = Router(namespace="reports")

    @router.mcp.tool(task=True)
    async def build(dataset: str, ctx: Context) -> str:
        return f"{dataset} background={ctx.is_background_task}"

    feature = Feature(name="reports", routers=[router])
    options = Mcp(extensions=(TasksExtension(),))
    app = Application(features=[feature], integrations=[options]).build(FastAPI())

    async with connected(app) as client:
        result = await client.call_tool("reports_build", {"dataset": "q3"})

    assert result.data == "q3 background=True"


def test_background_tool_rejects_gates() -> None:
    router = Router(requires=signed_in)

    @router.mcp.tool(task=True)
    async def report() -> str:
        return "done"

    feature = Feature(name="projects", routers=[router], providers=[Services])
    options = Mcp(extensions=(TasksExtension(),))

    with pytest.raises(FeatureConfigurationError, match="runs in the background"):
        Application(features=[feature], integrations=[options]).build(FastAPI())


def test_router_dependencies_are_rejected_above_operations() -> None:
    def audit() -> None:
        return None

    router = Router(dependencies=[Depends(audit)])

    @router.mcp.tool()
    async def report() -> str:
        return "done"

    with pytest.raises(ConfigurationError, match="do not run for MCP operations"):
        application(router)


def test_duplicate_operations_in_one_namespace_are_rejected() -> None:
    first = Router(namespace="projects")
    second = Router(namespace="projects")

    @first.mcp.tool()
    async def report() -> str:
        return "first"

    @second.mcp.tool(name="report")
    async def other() -> str:
        return "second"

    with pytest.raises(
        FeatureConfigurationError, match="Duplicate MCP tool 'projects_report'"
    ):
        application(first, second, providers=())


async def test_the_endpoint_is_served_below_the_composition_prefix() -> None:
    app = application(projects_router(), prefix="/api/v1")

    async with connected(app, "/api/v1/mcp", auth="ada") as client:
        result = await client.call_tool("projects_whoami")
    with TestClient(app) as http:
        unprefixed = http.post("/mcp")

    assert result.data == "ada"
    assert unprefixed.status_code == 404


def test_operations_need_the_integration() -> None:
    feature = Feature(name="projects", routers=[projects_router()])

    with pytest.raises(FeatureConfigurationError, match="declares MCP operations"):
        Application(features=[feature]).build(FastAPI())


def test_test_selection_builds_without_the_integration() -> None:
    feature = Feature(
        name="projects", routers=[projects_router()], providers=[Services]
    )
    composition = Application(features=[feature], integrations=[Mcp()])

    app = composition.for_test(features=["projects"], integrations=[]).build(FastAPI())

    with TestClient(app) as http:
        assert http.post("/mcp").status_code == 404


@pytest.mark.parametrize(
    ("status", "detail"), [(401, "Unauthorized"), (403, "Forbidden")]
)
async def test_http_gate_denials_keep_a_safe_mcp_error(
    status: int, detail: str
) -> None:
    @gate()
    def locked() -> bool:
        raise HTTPException(
            status, "private credentials", headers={"WWW-Authenticate": "private"}
        )

    router = Router(namespace="projects", requires=locked)

    @router.mcp.tool()
    async def lookup() -> str:
        pytest.fail("the gate denied this call")

    @router.mcp.prompt()
    async def review() -> str:
        pytest.fail("the gate denied this prompt")

    @router.mcp.resource("projects://status")
    async def summary() -> str:
        pytest.fail("the gate denied this resource")

    app = application(router, providers=())
    expected = {"code": f"http_{status}", "detail": detail}
    failed, text = await call(app, "projects_lookup")
    assert failed and json.loads(text) == expected
    async with connected(app) as agent:
        with pytest.raises(McpError) as prompt:
            await agent.get_prompt("projects_review")
        assert json.loads(str(prompt.value)) == expected
        with pytest.raises(McpError) as resource:
            await agent.read_resource("projects://projects/status")
        assert json.loads(str(resource.value)) == expected


async def test_mcp_gate_alternatives_use_the_tool_argument() -> None:
    @gate()
    def visible(project_id: int) -> bool:
        return project_id == 1

    router = Router(namespace="projects", requires=signed_in)

    @router.mcp.tool(requires=is_ada | visible)
    async def read() -> str:
        return "visible"

    app = application(router)
    assert await call(app, "projects_read", project_id=1, auth="bob") == (
        False,
        "visible",
    )
    failed, text = await call(app, "projects_read", project_id=2, auth="bob")
    assert failed and json.loads(text)["code"] == "forbidden"
