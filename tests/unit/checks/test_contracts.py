import json
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

import fastapi_canon.cli as canon_cli
from fastapi_canon.checks import analyze_error_contracts

PRELUDE = """
from collections.abc import AsyncIterator
from fastapi import Depends
from fastapi.sse import EventSourceResponse
from fastapi_canon import Router, Error, Feature, Inject
from fastapi_canon import WebSocketNamespace

class Missing(Exception):
    pass

class Unmapped(Exception):
    pass

missing = Error(error=Missing, status=404, code="missing", title="Missing")
router = Router()
channel = WebSocketNamespace("projects")
feature = Feature(name="projects", routers=[router], errors=[missing])
"""


@pytest.fixture
def analyze(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Callable[..., dict[str, Any]]:
    def run(source: str, prelude: str = PRELUDE) -> dict[str, Any]:
        (tmp_path / "api.py").write_text(dedent(prelude + source), encoding="utf-8")
        canon_cli.main(["check", "errors", str(tmp_path), "--format", "json"])
        report: dict[str, Any] = json.loads(capsys.readouterr().out)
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

@router.get(
    '/events',
    response_class=EventSourceResponse,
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


def test_sse_follows_iterated_service_generators(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        """
class Service:
    async def items(self) -> AsyncIterator[int]:
        yield 1
        raise Missing()

@router.get('/events', response_class=EventSourceResponse)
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
        (False, "@channel.method", [("websocket", "CAN001", "raises")]),
        (False, "@channel.method(raises=[missing])", []),
        (True, "@channel.method", []),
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
            'WebSocketNamespace("projects")',
            'WebSocketNamespace("projects", raises=[missing])',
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

@channel.method(raises={raises})
async def find() -> int:
    raise Archived()
""",
    )

    assert findings(report) == expected
    assert report["operations"][0]["complete"]


def test_websocket_unmapped_exception(analyze: Callable[..., dict[str, Any]]) -> None:
    report = analyze(
        """
@channel.method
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
from fastapi_canon import WebSocket, gate

@gate(raises=[missing])
def admit() -> bool:
    return True

socket = WebSocket("/ws", namespaces=[channel], requires=admit)

@channel.method()
async def read() -> None:
    raise Missing()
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

@channel.method(requires=accessible_project)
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


def test_websocket_child_methods_use_inherited_and_local_raises(
    analyze: Callable[..., dict[str, Any]],
) -> None:
    report = analyze(
        """
from fastapi_canon import WebSocket

class ChildFailed(Exception):
    pass

child_failed = Error(error=ChildFailed, status=409, code="child_failed")

projects = WebSocketNamespace("projects", raises=[missing])
tasks = projects.namespace("tasks", raises=[child_failed])
reviews = tasks.namespace("reviews")

@projects.method()
async def ping() -> int:
    return 1

@reviews.method()
async def inherited() -> int:
    raise Missing()

@reviews.method()
async def local() -> int:
    raise ChildFailed()

@reviews.method()
async def unmapped() -> int:
    raise Unmapped()

router.include_websocket(WebSocket("/ws", namespaces=[projects]))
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


INCLUDED = """
from fastapi_canon import WebSocket

reviews = channel.namespace("reviews")

@reviews.method
async def approve() -> None:
    raise Missing()
"""


@pytest.mark.parametrize(
    "mounts, expected",
    [
        ('WebSocket("/a", namespaces=[channel], raises=[missing])', []),
        ('WebSocket("/a", namespaces=(reviews,), raises=[missing])', []),
        (
            'groups = [channel]\nWebSocket("/a", namespaces=groups, raises=[missing])',
            [],
        ),
        (
            "def create(settings):\n"
            '    return WebSocket("/a", namespaces=[channel], raises=[missing])',
            [],
        ),
        (
            "def create(settings):\n"
            '    own = WebSocketNamespace("own")\n'
            "    groups = [own, channel]\n"
            '    return WebSocket("/a", namespaces=groups, raises=[missing])',
            [],
        ),
        (
            'WebSocket("/a", namespaces=[channel], raises=[missing])\n'
            'WebSocket("/b", namespaces=[channel], raises=[missing])',
            [],
        ),
        (
            'WebSocket("/a", namespaces=[channel], raises=[missing])\n'
            'WebSocket("/b", namespaces=[channel])',
            ["CAN001"],
        ),
        ('WebSocket("/a", namespaces=[channel])', ["CAN001"]),
        (
            'socket = WebSocket("/a", namespaces=[channel])\n'
            "Router(raises=[missing]).include_websocket(socket)",
            ["CAN001"],
        ),
    ],
    ids=[
        "socket",
        "child",
        "variable",
        "function",
        "function-variables",
        "every-socket",
        "one-of-two-sockets",
        "no-errors",
        "router",
    ],
)
def test_included_namespaces_inherit_the_errors_of_every_mount(
    analyze: Callable[..., dict[str, Any]], mounts: str, expected: list[str]
) -> None:
    report = analyze(f"{INCLUDED}\n{mounts}\n")
    [operation] = report["operations"]
    assert operation["complete"]
    assert [item["code"] for item in operation["diagnostics"]] == expected


@pytest.mark.parametrize(
    "mounts, complete",
    [
        (
            "def groups(): return [channel]\n"
            'WebSocket("/a", namespaces=groups(), raises=[missing])',
            False,
        ),
        (
            "def create(channel):\n"
            '    return WebSocket("/a", namespaces=[channel], raises=[missing])',
            False,
        ),
        (
            'options = {"raises": [missing]}\n'
            'WebSocket("/a", namespaces=[channel], **options)',
            False,
        ),
        (
            'def groups(): return [channel]\nWebSocket("/a", namespaces=groups())',
            True,
        ),
    ],
    ids=["unknown-children", "parameter", "expanded-options", "no-errors"],
)
def test_unresolved_inclusions_are_incomplete_when_the_socket_declares_errors(
    analyze: Callable[..., dict[str, Any]], mounts: str, complete: bool
) -> None:
    report = analyze(f"{INCLUDED}\n{mounts}\n")
    [operation] = report["operations"]
    assert operation["complete"] is complete


def test_sockets_resolve_namespaces_of_other_modules(
    analyze: Callable[..., dict[str, Any]], tmp_path: Path
) -> None:
    (tmp_path / "assembly.py").write_text(
        "import api\n"
        "from api import missing\n"
        "from fastapi_canon import WebSocket\n"
        'socket = WebSocket("/a", namespaces=[api.channel], raises=[missing])\n',
        encoding="utf-8",
    )
    report = analyze(INCLUDED)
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
    causes = json.loads(capsys.readouterr().out)["root_causes"]
    canon_cli.main(["check", "errors", str(tmp_path)])
    text = capsys.readouterr().out

    assert [(item["line"], item["operations"]) for item in causes] == [(20, 2), (32, 1)]
    assert "api.py:20: unresolved call: getattr(router, name) (2 operations)" in text
