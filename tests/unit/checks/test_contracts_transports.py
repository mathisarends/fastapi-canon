import json
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

import fastapi_canon.cli as canon_cli
from fastapi_canon.checks import analyze_error_contracts

PRELUDE = """
from collections.abc import AsyncIterator
from fastapi_canon import Error, Feature, Router, gate
from fastapi_canon.integrations.webrtc import Peer

class Missing(Exception):
    pass

missing = Error(error=Missing, status=404, code="missing")
router = Router(namespace="media")
jobs = Router(namespace="jobs")
feature = Feature(name="jobs", routers=[jobs], raises=[missing])
"""

HANDLERS = {
    "message stream": """
@jobs.ws.stream({raises})
async def handler(job_id: str) -> AsyncIterator[int]:
    raise Missing()
    yield 0
""",
    "binary stream": """
@router.stream("/frames", {raises})
async def handler() -> AsyncIterator[bytes]:
    raise Missing()
    yield b""
""",
    "socket": """
@router.socket("/ping", {raises})
async def handler(message: int) -> int:
    raise Missing()
""",
    "webrtc": """
@router.webrtc("/video", {raises})
async def handler() -> AsyncIterator[Peer]:
    raise Missing()
    yield
""",
    "tool": """
@jobs.mcp.tool({raises})
async def handler(job_id: str) -> int:
    raise Missing()
""",
    "resource": """
@jobs.mcp.resource("jobs://{{job_id}}", {raises})
async def handler(job_id: str) -> str:
    raise Missing()
""",
    "prompt": """
@jobs.mcp.prompt({raises})
async def handler(job_id: str) -> str:
    raise Missing()
""",
}
TRANSPORTS = {
    "message stream": "websocket",
    "binary stream": "websocket",
    "socket": "websocket",
    "webrtc": "webrtc",
    "tool": "mcp",
    "resource": "mcp",
    "prompt": "mcp",
}
OWNERS = {
    "message stream": 'Router(namespace="jobs"',
    "binary stream": 'Router(namespace="media"',
    "socket": 'Router(namespace="media"',
    "webrtc": 'Router(namespace="media"',
    "tool": 'Router(namespace="jobs"',
}


@pytest.fixture
def analyze(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Callable[..., dict[str, Any]]:
    def run(source: str, prelude: str = PRELUDE) -> dict[str, Any]:
        (tmp_path / "api.py").write_text(dedent(prelude + source), encoding="utf-8")
        canon_cli.main(["check", "errors", str(tmp_path), "--format", "json"])
        report: dict[str, Any] = json.loads(capsys.readouterr().out)["applications"][0][
            "report"
        ]
        return report

    return run


def gaps(report: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [
        (operation["transport"], item["code"], item["message"])
        for operation in report["operations"]
        for item in operation["diagnostics"]
        if item["code"] != "CAN004"
    ]


@pytest.mark.parametrize("form", HANDLERS)
def test_undeclared_errors_are_reported_on_every_transport(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(HANDLERS[form].format(raises=""))

    assert gaps(report) == [
        (TRANSPORTS[form], "CAN001", "api.Missing: api.missing is missing from raises")
    ]
    assert report["operations"][0]["complete"]


@pytest.mark.parametrize("form", HANDLERS)
def test_errors_declared_on_the_handler_are_accepted(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(HANDLERS[form].format(raises="raises=[missing]"))

    assert gaps(report) == []
    assert [item["function"] for item in report["operations"]] == ["api.handler"]


@pytest.mark.parametrize("form", OWNERS)
def test_errors_declared_on_the_owner_are_accepted(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    owner = OWNERS[form]
    report = analyze(
        HANDLERS[form].format(raises=""),
        PRELUDE.replace(owner, f"{owner}, raises=[missing]"),
    )

    assert gaps(report) == []
    assert len(report["operations"]) == 1


def test_parent_router_errors_do_not_cover_stream_bodies(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        HANDLERS["binary stream"].format(raises="")
        + "\nparent = Router(raises=[missing], include=[router])\n"
    )

    assert [code for _, code, _ in gaps(report)] == ["CAN001"]


@pytest.mark.parametrize("form", ["binary stream", "socket", "webrtc"])
def test_handshake_gates_are_followed(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(
        """
class Denied(Exception):
    pass

denied = Error(error=Denied, status=403, code="denied")

@gate(denied=denied)
def admit() -> bool:
    raise Missing()
"""
        + HANDLERS[form]
        .format(raises="requires=admit")
        .replace("    raise Missing()\n", "    pass\n")
    )

    assert [code for _, code, _ in gaps(report)] == ["CAN001"]


@pytest.mark.parametrize("form", ["binary stream", "socket", "webrtc"])
def test_gate_errors_cover_webrtc_but_not_accepted_socket_messages(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(
        """
@gate(raises=(missing,))
async def loaded() -> int:
    return 42
"""
        + HANDLERS[form].format(raises="requires=loaded")
    )
    assert report["incomplete_operations"] == 0
    assert [code for _, code, _ in gaps(report)] == (
        [] if form == "webrtc" else ["CAN001"]
    )


def test_parent_router_errors_cover_webrtc_sessions(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        HANDLERS["webrtc"].format(raises="")
        + "\nparent = Router(raises=[missing], include=[router])\n"
    )
    assert gaps(report) == []
    assert report["incomplete_operations"] == 0


def test_parent_router_errors_cover_mcp_operations(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        HANDLERS["tool"].format(raises="").replace("@jobs.", "@router.")
        + "\nparent = Router(raises=[missing], include=[router])\n"
    )

    assert gaps(report) == []
    assert report["incomplete_operations"] == 0


@pytest.mark.parametrize("route", ['post("/jobs"', 'sse.get("/jobs"'])
@pytest.mark.parametrize("operation", ["tool()", "prompt()"])
def test_route_errors_cover_mcp_operations_of_the_same_handler(
    analyze: Callable[..., dict[str, Any]], route: str, operation: str
) -> None:
    report = analyze(
        f"""
@router.{route}, raises=[missing])
@jobs.mcp.{operation}
async def handler() -> AsyncIterator[int]:
    raise Missing()
    yield 0
"""
    )

    assert [item["diagnostics"] for item in report["operations"]] == [[], []]
    assert report["incomplete_operations"] == 0


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            """
async def handler() -> str:
    raise Missing()

router.post("/jobs", raises=[missing])(handler)
jobs.mcp.tool()(handler)
""",
            id="both",
        ),
        pytest.param(
            """
@jobs.mcp.tool()
async def handler() -> str:
    raise Missing()

router.post("/jobs", raises=[missing])(handler)
""",
            id="route",
        ),
        pytest.param(
            """
@router.post("/jobs", raises=[missing])
async def handler() -> str:
    raise Missing()

jobs.mcp.tool()(handler)
""",
            id="tool",
        ),
    ],
)
def test_route_errors_cover_mcp_operations_registered_by_call(
    analyze: Callable[..., dict[str, Any]], source: str
) -> None:
    report = analyze(source)

    assert sorted(
        (item["transport"], item["diagnostics"]) for item in report["operations"]
    ) == [("http", []), ("mcp", [])]
    assert report["incomplete_operations"] == 0


def test_route_registered_in_another_module_covers_the_mcp_operation(
    analyze: Callable[..., dict[str, Any]], tmp_path: Path
) -> None:
    (tmp_path / "routes.py").write_text(
        "from api import handler, missing, router\n\n"
        'router.post("/jobs", raises=[missing])(handler)\n',
        encoding="utf-8",
    )
    report = analyze(
        """
@jobs.mcp.tool()
async def handler() -> str:
    raise Missing()
"""
    )

    assert sorted(
        (item["transport"], item["diagnostics"]) for item in report["operations"]
    ) == [("http", []), ("mcp", [])]


def test_routes_registered_in_a_helper_do_not_cover_the_mcp_operation(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        """
@jobs.mcp.tool()
async def handler() -> str:
    raise Missing()

def register(owner: Router) -> None:
    owner.post("/jobs", raises=[missing])(handler)
"""
    )

    assert ("mcp", "CAN001", "api.Missing: api.missing is missing from raises") in gaps(
        report
    )


def test_gate_errors_of_a_route_do_not_cover_its_mcp_operation(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        """
@gate(raises=[missing])
def admit() -> bool:
    raise Missing()

@router.post("/jobs", requires=admit)
@jobs.mcp.tool()
async def handler() -> str:
    raise Missing()
"""
    )

    assert gaps(report) == [
        ("mcp", "CAN001", "api.Missing: api.missing is missing from raises")
    ]


def test_router_gates_are_followed_for_mcp_operations(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        """
class Denied(Exception):
    pass

denied = Error(error=Denied, status=403, code="denied")

@gate(denied=denied)
def admit() -> bool:
    raise Missing()

guarded = Router(namespace="guarded", requires=admit)

@guarded.mcp.tool()
async def handler() -> str:
    return "ok"
"""
    )

    assert [code for _, code, _ in gaps(report)] == ["CAN001"]


def test_assigned_mcp_routes_are_followed(
    analyze: Callable[..., dict[str, Any]], tmp_path: Path
) -> None:
    (tmp_path / "tools.py").write_text(
        "from api import Missing, mcp\n\n"
        "@mcp.tool(raises=[])\n"
        "async def find() -> int:\n"
        "    raise Missing()\n",
        encoding="utf-8",
    )
    report = analyze(
        """
mcp = jobs.mcp

@mcp.prompt()
async def suggest() -> str:
    return "Suggest a job"
"""
    )

    assert {
        operation["function"]: [item["code"] for item in operation["diagnostics"]]
        for operation in report["operations"]
    } == {"api.suggest": [], "tools.find": ["CAN001"]}
    assert report["incomplete_operations"] == 0


def test_plain_fastmcp_servers_and_unrelated_decorators_are_ignored(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
from fastmcp import FastMCP

class Registry:
    def stream(self, path: str): return lambda function: function
    def socket(self, path: str): return lambda function: function
    def tool(self, function): return function

plain = FastMCP("Plain")
registry = Registry()

@plain.tool
def first() -> None:
    raise Missing()

@registry.stream("/a")
def second() -> None:
    raise Missing()

@registry.socket("/b")
def third() -> None:
    raise Missing()

@registry.tool
def fourth() -> None:
    raise Missing()
""")

    assert report["operations"] == []


@pytest.mark.parametrize(
    ("declaration", "decorator"),
    [
        ("Custom()", '@owner.stream("/frames")'),
        ("Custom()", '@owner.socket("/ping")'),
        ("create_router()", '@owner.stream("/frames")'),
        ("untyped()", '@owner.socket("/ping")'),
        ("Custom()", "@owner.mcp.tool()"),
        ("create_router()", "@owner.mcp.tool()"),
    ],
)
def test_handlers_of_indirect_owners_are_incomplete(
    analyze: Callable[..., dict[str, Any]], declaration: str, decorator: str
) -> None:
    report = analyze(f"""
class Custom(Router):
    pass

def create_router() -> Router:
    return Router()

def untyped():
    return Router()

owner = {declaration}

{decorator}
async def handler() -> None:
    raise Missing()
""")

    assert [item["complete"] for item in report["operations"]] == [False]
    assert report["contract_gaps"] == 0


def test_nested_declarations_are_incomplete(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
def register(path: str) -> None:
    @router.stream(path)
    async def frames() -> AsyncIterator[bytes]:
        yield b""

    @router.webrtc(path)
    async def video() -> AsyncIterator[Peer]:
        yield

    @jobs.mcp.tool()
    async def job() -> int:
        return 1
""")

    assert [item["complete"] for item in report["operations"]] == [False] * 3


GATE = """
class Denied(Exception):
    pass

denied = Error(error=Denied, status=403, code="denied")

@gate(denied=denied, raises=[{raises}])
def admit() -> bool:
    {body}
"""


@pytest.mark.parametrize("form", ["binary stream", "socket"])
def test_gate_errors_do_not_cover_failures_after_acceptance(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    report = analyze(
        GATE.format(raises="missing", body="return True")
        + HANDLERS[form].format(raises="requires=admit")
    )

    assert [code for _, code, _ in gaps(report)] == ["CAN001"]


@pytest.mark.parametrize(
    ("raises", "expected"), [("", ["CAN001"]), ("raises=[missing],", [])]
)
def test_parent_router_gates_are_followed_during_the_handshake(
    analyze: Callable[..., dict[str, Any]], raises: str, expected: list[str]
) -> None:
    report = analyze(
        GATE.format(raises="", body="raise Missing()")
        + f"""
@router.socket("/ping")
async def handler(message: int) -> int:
    return message

parent = Router({raises} requires=admit, include=[router])
"""
    )

    assert [code for _, code, _ in gaps(report)] == expected


def test_nested_handlers_follow_local_owners(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
class Registry:
    def tool(self, function): return function

def create() -> Router:
    local = Router(namespace="local")

    @local.mcp.tool()
    def created() -> None:
        raise Missing()

    return local

def register(owner: Router, other: Registry) -> None:
    @owner.mcp.tool()
    def tool() -> None:
        raise Missing()

    @owner.ws.method()
    async def method() -> None:
        raise Missing()

    @other.tool
    def unrelated() -> None:
        raise Missing()
""")

    assert [
        item["function"].split(".")[-1].split(":")[0] for item in report["operations"]
    ] == [
        "created",
        "tool",
        "method",
    ]
    assert [item["complete"] for item in report["operations"]] == [True, False, False]


@pytest.mark.parametrize(
    ("annotation", "decorator", "transport"),
    [
        ("McpRoutes", "tool", "mcp"),
        ("WebSocketRoutes", "method", "websocket"),
    ],
)
def test_typed_route_parameters_report_incomplete_coverage(
    analyze: Callable[..., dict[str, Any]],
    annotation: str,
    decorator: str,
    transport: str,
) -> None:
    report = analyze(f"""
from fastapi_canon.integrations.mcp import McpRoutes
from fastapi_canon.websockets import WebSocketRoutes

@jobs.get("/health")
async def health() -> str:
    return "ok"

async def called() -> None:
    raise Missing()

def register(routes: {annotation}) -> None:
    @routes.{decorator}()
    async def decorated() -> None:
        raise Missing()

    routes.{decorator}()(called)
""")

    assert [op["transport"] for op in report["operations"]] == [
        "http",
        transport,
        transport,
    ]
    assert report["incomplete_operations"] == 2
    assert [code for _, code, _ in gaps(report)] == ["CAN003", "CAN003"]


def test_route_arguments_identify_untyped_registration_helpers(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
def register(tools, /, web, *, methods):
    tools.tool()(handler)
    methods.method()(handler)
    web.add_api_route("/", handler)

def handler() -> str:
    raise Missing()

tools = jobs.mcp
register(tools, jobs, methods=jobs.ws)
""")
    assert [op["transport"] for op in report["operations"]] == [
        "mcp",
        "websocket",
        "http",
    ]
    assert report["incomplete_operations"] == 3
    assert [code for _, code, _ in gaps(report)] == ["CAN003"] * 3


def test_imported_registration_helper_receives_router_operations(
    tmp_path: Path,
) -> None:
    (tmp_path / "api.py").write_text(
        PRELUDE
        + """
from setup import declare

declare(jobs.mcp)
"""
    )
    (tmp_path / "setup.py").write_text("""
def handler() -> str:
    return "registered"

def declare(operations):
    operations.tool()(handler)
""")
    report = analyze_error_contracts([tmp_path])
    assert [op.transport for op in report.operations] == ["mcp"]
    assert report.incomplete == 1


def test_dynamic_endpoint_only_marks_its_own_route_incomplete(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
@jobs.get("/ready")
def ready() -> bool:
    return True

jobs.add_api_route("/dynamic", create_handler())
""")
    assert [op["complete"] for op in report["operations"]] == [True, False]
    assert [code for _, code, _ in gaps(report)] == ["CAN003"]


def test_registered_tools_are_compared_like_decorated_tools(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
def handler() -> None:
    raise Missing()

jobs.mcp.tool()(handler)
jobs.mcp.tool(name="named")(handler)
jobs.mcp.tool(raises=[missing])(handler)
jobs.mcp.tool(name="declared", raises=[missing])(handler)
""")

    assert [
        (item["function"], item["transport"], [d["code"] for d in item["diagnostics"]])
        for item in report["operations"]
    ] == [("api.handler", "mcp", codes) for codes in (["CAN001"], ["CAN001"], [], [])]
    assert report["incomplete_operations"] == 0


def test_tools_registered_with_unresolved_values_are_incomplete(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
from functools import partial

class Registry:
    def tool(self, function): return function

def handler() -> None:
    raise Missing()

registry = Registry()
registry.tool(handler)
jobs.mcp.tool()(partial(handler))

def register(owner: Router, other: Registry) -> None:
    owner.mcp.tool()(handler)
    other.tool(handler)

NAME = "named"

@jobs.mcp.tool(name=NAME)
def named() -> None:
    return None
""")

    assert [item["complete"] for item in report["operations"]] == [True, False, False]
    assert report["contract_gaps"] == 0


CALL_FORMS = {
    "tool": ("jobs.mcp.tool()(handler)", "mcp", "message"),
    "prompt": ("jobs.mcp.prompt()(handler)", "mcp", "message"),
    "named prompt": ('jobs.mcp.prompt(name="named")(handler)', "mcp", "message"),
    "resource": ('jobs.mcp.resource("jobs://all")(handler)', "mcp", "message"),
    "method": ("jobs.ws.method()(handler)", "websocket", "message"),
    "named method": ('jobs.ws.method(name="named")(handler)', "websocket", "message"),
    "message stream": ("jobs.ws.stream()(handler)", "websocket", "stream"),
    "named stream": ('jobs.ws.stream(name="named")(handler)', "websocket", "stream"),
    "binary stream": ('jobs.stream("/frames")(handler)', "websocket", "stream"),
    "socket": ('jobs.socket("/ping")(handler)', "websocket", "message"),
    "route": ('jobs.get("/")(handler)', "http", "message"),
    "add API route": ('jobs.add_api_route("/", handler)', "http", "message"),
    "named endpoint": (
        'jobs.add_api_route(path="/", endpoint=handler)',
        "http",
        "message",
    ),
    "webrtc": ('session = router.webrtc("/video")(handler)', "webrtc", "stream"),
}
CALLED_HANDLERS = {
    "message": """
async def handler() -> str:
    raise Missing()
""",
    "stream": """
async def handler() -> AsyncIterator[str]:
    raise Missing()
    yield ""
""",
}


@pytest.mark.parametrize("form", CALL_FORMS)
def test_functions_registered_by_a_call_are_compared(
    analyze: Callable[..., dict[str, Any]], form: str
) -> None:
    registration, transport, handler = CALL_FORMS[form]
    report = analyze(f"{CALLED_HANDLERS[handler]}\n{registration}\n")

    assert [item["function"] for item in report["operations"]] == ["api.handler"]
    assert gaps(report) == [
        (transport, "CAN001", "api.Missing: api.missing is missing from raises")
    ]
    assert report["incomplete_operations"] == 0


def test_calls_in_another_module_use_its_aliases_and_errors(
    analyze: Callable[..., dict[str, Any]], tmp_path: Path
) -> None:
    (tmp_path / "registrations.py").write_text(
        "from api import handler, jobs, missing as declared\n\n"
        "mcp = jobs.mcp\n"
        "ws = jobs.ws\n"
        "mcp.prompt()(handler)\n"
        "ws.method()(handler)\n"
        "ws.method(raises=[declared])(handler)\n",
        encoding="utf-8",
    )
    report = analyze(CALLED_HANDLERS["message"])

    assert [
        (Path(item["path"]).name, [d["code"] for d in item["diagnostics"]])
        for item in report["operations"]
    ] == [("registrations.py", codes) for codes in (["CAN001"], ["CAN001"], [])]
    assert report["incomplete_operations"] == 0


@pytest.mark.parametrize(
    "registration",
    [
        "jobs.mcp.prompt()(partial(handler))",
        'jobs.mcp.resource("jobs://all")(partial(handler))',
        "jobs.ws.method()(partial(handler))",
        "jobs.ws.stream()(partial(handler))",
        'jobs.get("/")(partial(handler))',
        'jobs.add_api_route("/", partial(handler))',
        "jobs.add_api_route(**settings)",
        'unknown().add_api_route("/", handler)',
        'def register(owner: Router) -> None:\n    owner.add_api_route("/", handler)',
        'router.webrtc("/video")(partial(handler))',
        "register = jobs.ws.method()\nregister(handler)",
        'register = jobs.mcp.resource("jobs://all")\nregister(handler)',
        "create_router().ws.method()(handler)",
        'create_router().get("/")(handler)',
        "for owner in unknown():\n    owner.ws.method()(handler)",
        "def register(owner: Router) -> None:\n    owner.ws.method()(handler)",
        'def register(owner: Router) -> None:\n    owner.get("/")(handler)',
    ],
)
def test_unresolved_call_registrations_are_incomplete(
    analyze: Callable[..., dict[str, Any]], registration: str
) -> None:
    report = analyze(f"""
from functools import partial

def create_router() -> Router:
    return Router()

async def handler() -> str:
    raise Missing()

{registration}
""")

    assert [item["complete"] for item in report["operations"]] == [False]
    assert report["contract_gaps"] == 0


def test_unrelated_calls_with_operation_names_are_ignored(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
from fastapi import APIRouter
from fastmcp import FastMCP

class Registry:
    def method(self, function): return function
    def stream(self, function): return function
    def prompt(self, function): return function
    def resource(self, uri): return lambda function: function

def handler() -> None:
    raise Missing()

registry = Registry()
registry.method(handler)
registry.stream(handler)
registry.prompt(handler)
registry.resource("a")(handler)
{"a": print}.get("a")(handler)
FastMCP("Plain").prompt(handler)
APIRouter().get("/")(handler)
APIRouter().add_api_route("/", handler)

def register_plain(registry, routes):
    registry.prompt()(handler)
    routes.add_api_route("/", handler)

register_plain(FastMCP("Plain"), APIRouter())

def call(callbacks, client) -> None:
    callbacks.get("a")(handler)
    client.stream("GET", "/")
""")

    assert report["operations"] == []


def test_an_uncalled_decorator_with_a_function_is_incomplete(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        CALLED_HANDLERS["message"] + "\njobs.mcp.tool(handler, raises=[missing])\n"
    )

    assert [code for _, code, _ in gaps(report)] == ["CAN003"]
