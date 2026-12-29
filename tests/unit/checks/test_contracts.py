import json
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

import fastapi_canon.cli as canon_cli
from fastapi_canon.checks import analyze_error_contracts
from fastapi_canon.checks.contracts import Review

PRELUDE = """
from collections.abc import AsyncIterator

from fastapi import Depends
from fastapi_canon import Router, Error, Feature, Inject
from fastapi_canon import Composition, WebSocket

class Missing(Exception):
    pass

class Unmapped(Exception):
    pass

missing = Error(error=Missing, status=404, code="missing", title="Missing")
router = Router()
channel = Router(namespace="projects")
feature = Feature(name="projects", routers=[router], raises=[missing])
"""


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


def findings(report: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [
        (operation["transport"], item["code"], item["message"].rsplit(" ", 1)[-1])
        for operation in report["operations"]
        for item in operation["diagnostics"]
    ]


@pytest.mark.parametrize("argument", ["Unmapped", "exception=Unmapped"])
def test_legacy_error_is_not_a_valid_contract(
    analyze: Callable[..., dict[str, Any]],
    argument: str,
) -> None:
    report = analyze(f"""
legacy = Error({argument}, status=404, code="unmapped")

@router.get("/declared", raises=[legacy])
def declared():
    raise Unmapped()

@router.get("/other")
def other():
    raise Unmapped()
""")

    declared, other = report["operations"]
    assert not declared["complete"]
    assert "error=" in declared["diagnostics"][0]["message"]
    assert other["diagnostics"][0]["code"] == "CAN002"


def test_report_is_an_immutable_snapshot_with_independent_json_data(
    tmp_path: Path,
) -> None:
    (tmp_path / "api.py").write_text(
        PRELUDE + "\n@router.get('/')\ndef endpoint() -> None:\n    raise Missing()\n",
        encoding="utf-8",
    )
    report = analyze_error_contracts([tmp_path])
    assert report.gaps == 1
    serialized = report.as_dict()
    serialized["operations"][0]["diagnostics"].clear()
    assert len(report.operations[0].diagnostics) == 1
    assert report.as_dict()["operations"][0]["diagnostics"][0]["code"] == "CAN001"
    with pytest.raises(FrozenInstanceError):
        report.operations = ()  # type: ignore[misc]  # Verify runtime rejection of rebinding.


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [("", [("sse", "CAN001", "raises")] * 2), ("raises=[missing]", [])],
)
def test_sse_dependency_and_body_errors_need_raises(
    analyze: Callable[..., dict[str, Any]],
    declaration: str,
    expected: list[tuple[str, str, str]],
) -> None:
    report = analyze(
        f"""
class Denied(Missing):
    pass

def authenticate() -> str:
    raise Denied()

@router.sse.get(
    '/events',
    dependencies=[Depends(authenticate)],
    {declaration}
)
async def events() -> AsyncIterator[int]:
    yield 1
    raise Missing()
""",
    )

    assert findings(report) == expected
    assert report["operations"][0]["complete"]


@pytest.mark.parametrize(
    "registration",
    [
        "router.sse.post('/events')(events)",
        "streams = router.sse\nstreams.get('/events')(events)",
        "router.sse.api_route('/events', methods=['GET', 'POST'])(events)",
    ],
)
def test_sse_registration_checks_generator_errors(
    analyze: Callable[..., dict[str, Any]], registration: str
) -> None:
    report = analyze(f"""
async def events() -> AsyncIterator[int]:
    yield 1
    raise Missing()

{registration}
""")
    assert findings(report) == [("sse", "CAN001", "raises")]


def test_sse_follows_iterated_service_generators(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        """
class Service:
    async def items(self) -> AsyncIterator[int]:
        yield 1
        raise Missing()

@router.sse.get('/events')
async def events(service: Inject[Service]) -> AsyncIterator[int]:
    async for item in service.items():
        yield item
""",
    )

    (operation,) = report["operations"]
    (diagnostic,) = operation["diagnostics"]
    assert diagnostic["code"] == "CAN001"
    assert diagnostic["trace"] == ["api.events", "api.Service.items"]


@pytest.mark.parametrize(
    ("shared", "decorator", "expected"),
    [
        (False, "@channel.ws.method()", [("websocket", "CAN001", "raises")]),
        (False, "@channel.ws.method(raises=[missing])", []),
        (True, "@channel.ws.method()", []),
    ],
)
def test_websocket_method_errors_need_raises(
    analyze: Callable[..., dict[str, Any]],
    shared: bool,
    decorator: str,
    expected: list[tuple[str, str, str]],
) -> None:
    prelude = (
        PRELUDE.replace(
            'Router(namespace="projects")',
            'Router(namespace="projects", raises=[missing])',
        )
        if shared
        else PRELUDE
    )
    report = analyze(
        f"""
class Service:
    async def find(self) -> int:
        raise Missing()

{decorator}
async def find(service: Inject[Service]) -> int:
    return await service.find()
""",
        prelude,
    )

    assert findings(report) == expected
    assert report["operations"][0]["complete"]


@pytest.mark.parametrize(
    ("raises", "expected"),
    [
        pytest.param("[missing]", [], id="declared-base"),
        pytest.param("[]", [("websocket", "CAN001", "raises")], id="undeclared"),
    ],
)
def test_websocket_method_declarations_cover_exception_subclasses(
    analyze: Callable[..., dict[str, Any]],
    raises: str,
    expected: list[tuple[str, str, str]],
) -> None:
    report = analyze(
        f"""
class Archived(Missing):
    pass

@channel.ws.method(raises={raises})
async def find() -> int:
    raise Archived()
""",
    )

    assert findings(report) == expected
    assert report["operations"][0]["complete"]


def test_websocket_unmapped_exception(analyze: Callable[..., dict[str, Any]]) -> None:
    report = analyze(
        """
@channel.ws.method()
async def find() -> int:
    raise Unmapped()
""",
    )

    assert [item["code"] for item in report["operations"][0]["diagnostics"]] == [
        "CAN002"
    ]


def test_socket_handshake_errors_do_not_cover_method_failures(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
from fastapi_canon import gate

@gate(raises=[missing])
def admit() -> bool:
    return True

sessions = Router(namespace="sessions", websocket=WebSocket("/s", requires=admit))

@sessions.ws.method()
async def read() -> None:
    raise Missing()
""")
    assert findings(report) == [("websocket", "CAN001", "raises")]


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        ("Router(requires=admit, include=[channel])", []),
        (
            'Router(websocket=WebSocket("/s"), requires=admit, include=[channel])',
            [("websocket", "CAN001", "raises")],
        ),
    ],
    ids=["shared-connection", "own-connection"],
)
def test_router_gate_errors_cover_calls_only_below_the_connection(
    analyze: Callable[..., dict[str, Any]],
    declaration: str,
    expected: list[tuple[str, str, str]],
) -> None:
    report = analyze(f"""
from fastapi_canon import gate

@gate(raises=[missing])
def admit() -> bool:
    return True

parent = {declaration}

@channel.ws.method()
async def read() -> None:
    raise Missing()
""")
    assert findings(report) == expected
    assert report["incomplete_operations"] == 0


def test_connection_gates_are_followed(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
from fastapi_canon import gate

@gate()
def admit() -> bool:
    raise Missing()

sessions = Router(namespace="sessions", websocket=WebSocket("/s", requires=admit))

@sessions.ws.stream()
async def watch() -> AsyncIterator[int]:
    yield 1
""")
    assert findings(report) == [("websocket", "CAN001", "raises")]


def test_gate_values_contribute_loading_failures_and_method_calls(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze("""
from fastapi_canon import gate

class Archived(Exception):
    pass

class Project:
    async def archive(self) -> None:
        raise Archived()

class Projects:
    async def open(self, project_id: int) -> Project:
        if project_id == 1:
            raise Unmapped()
        raise Missing()

@gate(raises=[missing])
async def accessible_project(project_id: int, projects: Inject[Projects]) -> Project:
    return await projects.open(project_id)

@router.get("/projects/{project_id}", requires=accessible_project)
async def archive(project: Inject[Project]) -> None:
    await project.archive()

@channel.ws.method(requires=accessible_project)
async def cancel(project_id: int, project: Inject[Project]) -> None:
    await project.archive()
""")
    for operation in report["operations"]:
        messages = [item["message"] for item in operation["diagnostics"]]
        assert [message.split(":")[0] for message in messages] == [
            "api.Archived",
            "api.Unmapped",
        ]
    assert [item["transport"] for item in report["operations"]] == ["http", "websocket"]


def test_websocket_operations_use_inherited_and_local_raises(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        """
class ChildFailed(Exception):
    pass

child_failed = Error(error=ChildFailed, status=409, code="child_failed")

reviews = Router(namespace="reviews")
tasks = Router(namespace="tasks", raises=[child_failed], include=[reviews])
projects = Router(namespace="projects", raises=[missing], include=[tasks])

@projects.ws.method()
async def ping() -> int:
    return 1

@reviews.ws.method()
async def inherited() -> int:
    raise Missing()

@reviews.ws.stream()
async def local() -> AsyncIterator[int]:
    yield 1
    raise ChildFailed()

@reviews.ws.method()
async def unmapped() -> int:
    raise Unmapped()
""",
    )

    operations = {
        operation["function"]: operation for operation in report["operations"]
    }
    assert {
        name: [item["code"] for item in operation["diagnostics"]]
        for name, operation in operations.items()
    } == {
        "api.ping": [],
        "api.inherited": [],
        "api.local": [],
        "api.unmapped": ["CAN002"],
    }
    assert all(operation["complete"] for operation in operations.values())


def test_assigned_websocket_routes_are_followed(
    analyze: Callable[..., dict[str, Any]], tmp_path: Path
) -> None:
    (tmp_path / "realtime.py").write_text(
        "from api import Missing, ws\n\n"
        "@ws.method()\n"
        "async def find() -> int:\n"
        "    raise Missing()\n",
        encoding="utf-8",
    )
    report = analyze(
        """
ws = channel.ws

@ws.stream()
async def watch() -> AsyncIterator[int]:
    yield 1
    raise Unmapped()
""",
    )

    assert {
        operation["function"]: [item["code"] for item in operation["diagnostics"]]
        for operation in report["operations"]
    } == {"api.watch": ["CAN002"], "realtime.find": ["CAN001"]}
    assert report["incomplete_operations"] == 0


OPERATION = """
@channel.ws.method()
async def approve() -> None:
    raise Missing()
"""
RAISING = "WebSocket(raises=[missing])"


@pytest.mark.parametrize(
    "declarations, expected",
    [
        (f"Composition(features=[feature], websocket={RAISING})", []),
        (
            f"socket = {RAISING}\nComposition(features=[feature], websocket=socket)",
            [],
        ),
        (
            "def create(settings):\n"
            f"    return Composition(features=[feature], websocket={RAISING})",
            [],
        ),
        (
            f"Composition(features=[feature], websocket={RAISING})\n"
            f"Composition(features=[], websocket={RAISING})",
            [],
        ),
        (
            f"Composition(features=[feature], websocket={RAISING})\n"
            "Composition(features=[])",
            ["CAN001"],
        ),
        ('Composition(features=[feature], websocket=WebSocket("/a"))', ["CAN001"]),
        ("Composition(features=[feature], websocket=None)", ["CAN001"]),
        ("Router(raises=[missing], include=[channel])", []),
        ('Router(websocket=WebSocket("/a", raises=[missing]), include=[channel])', []),
        (
            'Router(websocket=WebSocket("/a"), include=[channel])\n'
            f"Composition(features=[feature], websocket={RAISING})",
            ["CAN001"],
        ),
    ],
    ids=[
        "composition",
        "variable",
        "function",
        "every-composition",
        "one-of-two-compositions",
        "no-errors",
        "no-socket",
        "parent-router",
        "parent-connection",
        "other-connection",
    ],
)
def test_operations_inherit_the_errors_of_their_connection(
    analyze: Callable[..., dict[str, Any]], declarations: str, expected: list[str]
) -> None:
    report = analyze(f"{OPERATION}\n{declarations}\n")
    [operation] = report["operations"]
    assert operation["complete"]
    assert [item["code"] for item in operation["diagnostics"]] == expected


@pytest.mark.parametrize(
    "declarations",
    [
        f"def settings(): return {RAISING}\n"
        "Composition(features=[feature], websocket=settings())",
        "def create(socket):\n"
        "    return Composition(features=[feature], websocket=socket)",
        'options = {"raises": [missing]}\n'
        "Composition(features=[feature], websocket=WebSocket(**options))",
        "options = {}\nComposition(features=[feature], **options)",
        "def settings(): return WebSocket()\n"
        "Router(websocket=settings(), include=[channel])",
    ],
    ids=["call", "parameter", "expanded-socket", "expanded-composition", "router"],
)
def test_unresolved_connections_are_incomplete(
    analyze: Callable[..., dict[str, Any]], declarations: str
) -> None:
    report = analyze(f"{OPERATION}\n{declarations}\n")
    [operation] = report["operations"]
    assert not operation["complete"]


def test_compositions_of_other_modules_share_their_connection_errors(
    analyze: Callable[..., dict[str, Any]], tmp_path: Path
) -> None:
    (tmp_path / "assembly.py").write_text(
        "import api\n"
        "from api import missing\n"
        "from fastapi_canon import Composition, WebSocket\n"
        "app = Composition(\n"
        "    features=[api.feature], websocket=WebSocket(raises=[missing])\n"
        ")\n",
        encoding="utf-8",
    )
    report = analyze(OPERATION)
    assert findings(report) == []
    assert report["incomplete_operations"] == 0


def test_method_decorators_of_other_objects_are_ignored(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        """
class Registry:
    def method(self, function: object) -> object:
        return function

other = Registry()

@other.method
async def find() -> int:
    raise Missing()
""",
    )

    assert report["operations"] == []


def test_loops_propagate_explicit_exceptions(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        """
@router.get('/items')
def items(values: list[int]) -> None:
    for value in values:
        if value:
            raise Missing()
    while values:
        values = []
""",
    )

    assert findings(report) == [("http", "CAN001", "raises")]
    assert report["operations"][0]["complete"]


def test_root_causes_rank_shared_gaps_by_affected_operations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = """
def lookup(name: str) -> None:
    getattr(router, name)()

@router.get("/a")
def first() -> None:
    lookup("a")

@router.get("/b")
def second() -> None:
    lookup("b")

@router.get("/c")
def third() -> None:
    getattr(router, "c")()
"""
    (tmp_path / "api.py").write_text(dedent(PRELUDE + source), encoding="utf-8")

    canon_cli.main(["check", "errors", str(tmp_path), "--format", "json"])
    causes = json.loads(capsys.readouterr().out)["applications"][0]["report"][
        "root_causes"
    ]
    canon_cli.main(["check", "errors", str(tmp_path)])
    text = capsys.readouterr().out

    assert [(item["line"], item["operations"]) for item in causes] == [(20, 2), (32, 1)]
    assert "api.py:20: unresolved call: getattr(router, name) (2 operations)" in text


UNUSED = """
class Protected(Exception):
    pass

class Invalid(Exception):
    pass

protected = Error(error=Protected, status=409, code="protected")
invalid = Error(error=Invalid, status=502, code="invalid")
"""


def unused(report: dict[str, Any]) -> list[str]:
    return [
        item["message"]
        for operation in report["operations"]
        for item in operation["diagnostics"]
        if item["code"] == "CAN004"
    ]


@pytest.mark.parametrize(
    "declaration",
    [
        "@router.get('/items', raises=[missing, invalid, protected])",
        "@channel.ws.method(raises=[missing, invalid, protected])",
    ],
)
def test_declared_errors_that_no_path_raises_are_noted(
    analyze: Callable[..., dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    declaration: str,
) -> None:
    report = analyze(
        UNUSED
        + f"""
{declaration}
async def read() -> None:
    raise Missing()
"""
    )
    status = canon_cli.main(
        ["check", "errors", str(tmp_path), "--fail-on", "warning", "--require-complete"]
    )

    assert unused(report) == [
        "api.invalid is declared but no analyzed path raises it",
        "api.protected is declared but no analyzed path raises it",
    ]
    assert report["contract_gaps"] == 0 and report["operations"][0]["complete"]
    assert status == 0
    assert "CAN004 [api.read] api.invalid is declared" in capsys.readouterr().out


def test_shared_declarations_are_not_noted(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        UNUSED
        + """
from fastapi_canon import gate

@gate(denied=protected, raises=[invalid])
def admit() -> bool:
    return True

shared = Router(raises=[invalid])
named = Router(
    namespace="named", raises=[invalid], websocket=WebSocket(raises=[protected])
)
tools = Router(namespace="tools", raises=[invalid])

@shared.get("/items", requires=admit, raises=[protected])
async def read() -> None:
    return None

@named.ws.method()
async def call() -> None:
    return None

@tools.mcp.tool()
async def tool() -> None:
    return None
"""
    )

    assert unused(report) == []
    assert report["incomplete_operations"] == 0


def test_unused_declarations_need_a_complete_analysis_of_application_exceptions(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        UNUSED
        + """
class Archived(Missing):
    pass

archived = Error(error=Archived, status=410, code="archived")
timeout = Error(error=TimeoutError, status=504, code="timeout")

def fail(error: Missing) -> None:
    raise error

@router.get("/library", raises=[timeout])
async def library() -> None:
    return None

@router.get("/base", raises=[missing, archived])
async def base() -> None:
    fail(Missing())

@router.get("/unknown", raises=[invalid])
async def unknown(name: str) -> None:
    getattr(router, name)()
"""
    )

    assert unused(report) == []
    assert [item["complete"] for item in report["operations"]] == [True, True, False]


def test_installed_code_outside_the_roots_is_assumed_to_raise_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, shared = tmp_path / "src", tmp_path / "shared"
    source.mkdir()
    shared.mkdir()
    monkeypatch.syspath_prepend(str(shared))
    (shared / "first_party_store.py").write_text(
        "from api_errors import Missing\n\n"
        "class Store:\n    def get(self) -> None:\n        raise Missing()\n",
        encoding="utf-8",
    )
    (source / "api_errors.py").write_text(
        "class Missing(Exception): pass\n", encoding="utf-8"
    )
    (source / "api.py").write_text(
        dedent("""
        from typing import Protocol
        from dishka import Provider, Scope, provide
        from fastapi_canon import Error, Inject, Router
        from api_errors import Missing
        from first_party_store import Store

        missing = Error(error=Missing, status=404, code="missing")
        router = Router()

        class Port(Protocol):
            def get(self) -> None: ...

        class AppProvider(Provider):
            store = provide(Store, provides=Port, scope=Scope.REQUEST)

        @router.get("/direct", raises=[missing])
        def direct() -> None:
            Store().get()

        @router.get("/port", raises=[missing])
        def port(store: Inject[Port]) -> None:
            store.get()
        """),
        encoding="utf-8",
    )

    def found(*references: Path) -> list[list[str]]:
        report = analyze_error_contracts([source], references)
        return [
            [item.code for item in operation.diagnostics]
            for operation in report.operations
        ]

    assert found() == [["CAN004"], ["CAN004"]]
    assert found(shared) == [[], []]


@pytest.mark.parametrize(
    "provider",
    [
        """
class AppProvider(Provider):
    @provide(scope=Scope.REQUEST)
    def client(self) -> Client:
        raise Invalid()
""",
        """
class Connected(Client):
    def __init__(self) -> None:
        raise Invalid()

class AppProvider(Provider):
    client = provide(Connected, provides=Client, scope=Scope.REQUEST)
""",
        """
def connect() -> Client:
    raise Invalid()

provider = Provider(scope=Scope.REQUEST)
provider.provide(connect)
""",
    ],
    ids=["method", "class", "function"],
)
def test_errors_raised_by_providers_are_not_noted(
    analyze: Callable[..., dict[str, Any]], provider: str
) -> None:
    report = analyze(
        UNUSED
        + """
from dishka import Provider, Scope, provide

class Client:
    pass
"""
        + provider
        + """
@router.get("/items", raises=[invalid, protected])
async def read(client: Inject[Client]) -> None:
    return None
"""
    )

    assert unused(report) == [
        "api.protected is declared but no analyzed path raises it"
    ]


def test_review_without_operation_covers_every_path_through_its_function(
    tmp_path: Path,
) -> None:
    source = """
def notify() -> None:
    raise Missing()

@router.get("/first")
def first() -> None:
    notify()

@router.get("/second")
def second() -> None:
    notify()

@router.get("/third")
def third() -> None:
    raise Missing()
"""
    (tmp_path / "api.py").write_text(dedent(PRELUDE + source), encoding="utf-8")
    review = Review(None, "api.Missing", "api.notify", "Reviewed.")
    stale = Review(None, "api.Unmapped", "api.notify", "Reviewed.")

    report = analyze_error_contracts([tmp_path], reviewed=[review, stale])

    assert [
        [item.code for item in operation.diagnostics] for operation in report.operations
    ] == [[], [], ["CAN001"]]
    assert [item.operation for item in report.reviewed] == ["api.first", "api.second"]
    assert report.stale == (stale,)


def test_review_without_operation_is_unsettled_while_an_operation_is_incomplete(
    tmp_path: Path,
) -> None:
    source = """
@router.get("/items")
def read(name: str) -> None:
    getattr(router, name)()
"""
    (tmp_path / "api.py").write_text(dedent(PRELUDE + source), encoding="utf-8")
    review = Review(None, "api.Missing", "api.notify", "Reviewed.")

    report = analyze_error_contracts([tmp_path], reviewed=[review])

    assert report.unverified == (review,)
    assert report.stale == ()


def test_review_accepts_only_its_operation_error_and_path(tmp_path: Path) -> None:
    source = """
def first_helper() -> None:
    raise Missing()

def second_helper() -> None:
    raise Missing()

@router.get("/first")
def first() -> None:
    first_helper()
    raise Unmapped()

@router.get("/second")
def second() -> None:
    second_helper()
"""
    (tmp_path / "api.py").write_text(dedent(PRELUDE + source), encoding="utf-8")
    accepted = Review("api.first", "api.Missing", "api.first_helper", "Reviewed.")
    stale = Review("api.second", "api.Missing", "api.first_helper", "Reviewed.")

    report = analyze_error_contracts([tmp_path], reviewed=[accepted, stale])

    first, second = report.operations
    assert [item.code for item in first.diagnostics] == ["CAN002"]
    assert [item.code for item in second.diagnostics] == ["CAN001"]
    assert report.reviewed == (accepted,)
    assert report.stale == (stale,)


def test_review_does_not_hide_another_path_to_the_same_error(tmp_path: Path) -> None:
    source = """
def reviewed() -> None:
    raise Missing()

def deeper() -> None:
    raise Missing()

def unreviewed() -> None:
    deeper()

@router.get("/items")
def read() -> None:
    reviewed()
    unreviewed()
"""
    (tmp_path / "api.py").write_text(dedent(PRELUDE + source), encoding="utf-8")
    review = Review("api.read", "api.Missing", "api.reviewed", "Reviewed.")

    report = analyze_error_contracts([tmp_path], reviewed=[review])

    [finding] = report.operations[0].diagnostics
    assert finding.trace == ("api.read", "api.unreviewed", "api.deeper")
    assert report.reviewed == (review,)


@pytest.mark.parametrize("calls", ["direct(), detached()", "detached(), direct()"])
def test_review_outcome_does_not_depend_on_statement_order(
    tmp_path: Path, calls: str
) -> None:
    source = f"""
def leaf() -> None:
    raise Missing()

def direct() -> None:
    leaf()

def detached() -> None:
    leaf()

@router.get("/items")
def read() -> None:
    {calls}
"""
    (tmp_path / "api.py").write_text(dedent(PRELUDE + source), encoding="utf-8")
    review = Review("api.read", "api.Missing", "api.detached", "Reviewed.")

    report = analyze_error_contracts([tmp_path], reviewed=[review])

    [finding] = report.operations[0].diagnostics
    assert finding.trace == ("api.read", "api.direct", "api.leaf")
    assert report.reviewed == (review,)
    assert report.stale == ()
