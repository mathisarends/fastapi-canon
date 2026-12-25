import json
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

import fastapi_canon.cli as canon_cli

PRELUDE = """
from fastapi.sse import EventSourceResponse
from fastapi_canon import Router, Error, Feature
from fastapi_canon import WebSocket
raise RuntimeError('Source must never be imported')
class Missing(Exception): pass
def fail(): raise Missing()
"""


@pytest.fixture
def analyze(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Callable[[str], tuple[int, dict[str, Any]]]:
    def run(body: str) -> tuple[int, dict[str, Any]]:
        (tmp_path / "api.py").write_text(
            dedent(PRELUDE) + dedent(body), encoding="utf-8"
        )
        status = canon_cli.main(
            [
                "check",
                "errors",
                str(tmp_path),
                "--fail-on",
                "warning",
                "--require-complete",
                "--format",
                "json",
            ]
        )
        return status, json.loads(capsys.readouterr().out)["applications"][0]["report"]

    return run


@pytest.mark.parametrize(
    ("mapping", "location", "expected_status", "codes"),
    [
        pytest.param("none", "global", 1, ["CAN002"], id="none-global"),
        pytest.param("none", "local", 1, ["CAN002"], id="none-local"),
        pytest.param("registered", "global", 1, ["CAN001"], id="registered-global"),
        pytest.param("declared", "global", 0, [], id="declared-global"),
        pytest.param("declared", "local", 0, [], id="declared-local"),
    ],
)
def test_factory_error_mappings_and_helpers(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
    mapping: str,
    location: str,
    expected_status: int,
    codes: list[str],
) -> None:
    declaration = (
        "missing = Error(error=Missing, status=404, code='missing', title='Missing')"
    )
    global_declaration = declaration if location == "global" else ""
    local_declaration = declaration if location == "local" else "pass"
    listed = (
        "feature = Feature(name='api', raises=[missing])"
        if mapping == "registered"
        else ""
    )
    raises = ", raises=[missing]" if mapping == "declared" else ""
    status, report = analyze(f"""
{global_declaration}
{listed}
def create_router():
    {local_declaration}
    router = Router()
    def helper(): fail()
    @router.get('/'{raises})
    def endpoint(): helper()
    return router
""")
    (operation,) = report["operations"]
    assert operation["complete"] and operation["transport"] == "http"
    assert operation["function"] == "api.create_router.<locals>.endpoint"
    assert status == expected_status
    trace = [
        "api.create_router.<locals>.endpoint",
        "api.create_router.<locals>.helper",
        "api.fail",
    ]
    assert [(d["code"], d["trace"]) for d in operation["diagnostics"]] == [
        (code, trace) for code in codes
    ]


def test_distinct_factories_and_repeated_calls_keep_contracts_isolated(
    analyze: Callable[[str], tuple[int, dict[str, Any]]], tmp_path: Path
) -> None:
    body = """
def first():
    missing = Error(error=Missing, status=404, code='missing', title='Missing')
    router = Router()
    @router.get('/', raises=[missing])
    def endpoint(): fail()
    return router
def second():
    router = Router()
    @router.get('/')
    def endpoint(): fail()
    return router
one = first()
two = first()
three = second()
"""
    status, report = analyze(body)
    first, second = report["operations"]
    assert status == 1 and report["incomplete_operations"] == 0
    assert first["function"] == "api.first.<locals>.endpoint"
    assert second["function"] == "api.second.<locals>.endpoint"
    assert first["diagnostics"] == []
    assert [d["code"] for d in second["diagnostics"]] == ["CAN002"]
    lines = (tmp_path / "api.py").read_text().splitlines()
    assert lines[first["line"] - 1].strip() == "@router.get('/', raises=[missing])"
    assert lines[second["line"] - 1].strip() == "@router.get('/')"
    assert Path(first["path"]) == tmp_path / "api.py"


def test_uncalled_factory_is_a_source_owned_declaration(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
def unused_factory():
    router = Router()
    @router.get('/')
    def endpoint(): pass
    return router
""")
    assert status == 0 and len(report["operations"]) == 1
    assert report["operations"][0]["complete"]


@pytest.mark.parametrize(
    ("decorator", "body", "transport", "exit_status", "codes"),
    [
        ("get('/')", "return 1", "http", 0, []),
        (
            "get('/', response_class=EventSourceResponse)",
            "yield 1; fail()",
            "sse",
            1,
            ["CAN002"],
        ),
    ],
)
def test_transport_and_deferred_execution_are_preserved(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
    decorator: str,
    body: str,
    transport: str,
    exit_status: int,
    codes: list[str],
) -> None:
    status, report = analyze(f"""
def factory():
    router = Router()
    @router.{decorator}
    async def endpoint(): {body}
    return router
""")
    (operation,) = report["operations"]
    assert operation["transport"] == transport and operation["complete"]
    assert status == exit_status
    assert [d["code"] for d in operation["diagnostics"]] == codes


def test_local_websocket_uses_factory_scope(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
def factory():
    channel = Router(namespace="projects", websocket=WebSocket("/ws"))
    @channel.ws.method()
    async def endpoint(): fail()
    return channel
""")
    (operation,) = report["operations"]
    assert (
        status == 1 and operation["complete"] and operation["transport"] == "websocket"
    )
    assert operation["function"] == "api.factory.<locals>.endpoint"
    assert [d["code"] for d in operation["diagnostics"]] == ["CAN002"]


def test_a_factory_socket_shares_its_errors_with_its_operations(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
missing = Error(error=Missing, status=404, code='missing')
def factory():
    socket = WebSocket("/ws", raises=[missing])
    channel = Router(namespace="projects", websocket=socket)
    @channel.ws.method()
    async def endpoint(): fail()
    return channel
""")
    (operation,) = report["operations"]
    assert status == 0 and operation["complete"]
    assert operation["diagnostics"] == []


def test_multiple_returned_routers_share_the_application_catalog(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
missing = Error(error=Missing, status=404, code='missing', title='Missing')
def factory():
    first = Router()
    second = Router()
    @first.get('/', raises=[missing])
    def declared(): fail()
    @second.get('/')
    def undeclared(): fail()
    return first, second
""")
    declared, undeclared = report["operations"]
    assert status == 1 and report["incomplete_operations"] == 0
    assert declared["diagnostics"] == []
    assert [d["code"] for d in undeclared["diagnostics"]] == ["CAN001"]


@pytest.mark.parametrize(
    "factory",
    [
        pytest.param(
            "def factory(flag):\n    router = Router()\n    @router.get('/')\n    def endpoint(): fail()\n    return router",
            id="factory-parameter",
        ),
        pytest.param(
            "def factory():\n    router = Router()\n    if flag: router = Router()\n    @router.get('/')\n    def endpoint(): fail()\n    return router",
            id="conditional-router",
        ),
        pytest.param(
            "def factory():\n    router = Router()\n    router = Router()\n    @router.get('/')\n    def endpoint(): fail()\n    return router",
            id="reassigned-router",
        ),
        pytest.param(
            "def factory():\n    router = choose_router()\n    @router.get('/')\n    def endpoint(): fail()\n    return router",
            id="unknown-router-call",
        ),
        pytest.param(
            "def factory():\n    router = Router()\n    captured = choose_value()\n    @router.get('/')\n    def endpoint(): fail()\n    return router",
            id="unknown-local-call",
        ),
        pytest.param(
            "def factory():\n    router = Router()\n    captured = 1 if flag else 2\n    @router.get('/')\n    def endpoint(): fail()\n    return router",
            id="conditional-local",
        ),
        pytest.param(
            "def factory():\n    router = Router()\n    @router.get('/')\n    def endpoint(): fail()\n    return choose_router()",
            id="unknown-return-call",
        ),
        pytest.param(
            "@decorate\ndef factory():\n    router = Router()\n    @router.get('/')\n    def endpoint(): fail()\n    return router",
            id="decorated-factory",
        ),
    ],
)
def test_dynamic_factories_remain_incomplete(
    analyze: Callable[[str], tuple[int, dict[str, Any]]], factory: str
) -> None:
    status, report = analyze(factory)
    (operation,) = report["operations"]
    assert status == 1 and not operation["complete"]
    assert [d["code"] for d in operation["diagnostics"]] == ["CAN003"]
    assert "nested route" in operation["diagnostics"][0]["message"]


def test_arbitrary_endpoint_decorator_does_not_become_complete(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
def factory():
    router = Router()
    @router.get('/')
    @decorate
    def endpoint(): fail()
    return router
""")
    (operation,) = report["operations"]
    assert status == 1 and not operation["complete"]
    assert any(
        d["code"] == "CAN003" and "decorator" in d["message"]
        for d in operation["diagnostics"]
    )


def test_repeated_local_endpoint_names_remain_explicitly_incomplete(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
def factory():
    router = Router()
    @router.get('/one')
    def endpoint(): pass
    @router.get('/two')
    def endpoint(): pass
    return router
""")
    assert status == 1 and report["incomplete_operations"] == 2
    assert len({op["function"] for op in report["operations"]}) == 2


def test_module_uncertainty_still_applies_inside_factory(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
if unknown_flag: flag = True
def factory():
    router = Router()
    @router.get('/')
    def endpoint(): pass
    return router
""")
    (operation,) = report["operations"]
    assert status == 1 and not operation["complete"]
    assert any("conditional module" in d["message"] for d in operation["diagnostics"])


def test_many_factories_keep_stable_independent_reports(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze(
        "\n".join(
            f"""
def factory_{index}():
    router = Router()
    @router.get('/')
    def endpoint(): fail()
    return router
"""
            for index in range(100)
        )
    )
    assert status == 1 and len(report["operations"]) == 100
    assert report["incomplete_operations"] == 0 and report["contract_gaps"] == 100
    assert {op["function"] for op in report["operations"]} == {
        f"api.factory_{index}.<locals>.endpoint" for index in range(100)
    }


@pytest.mark.parametrize(
    "capture", ["unknown_name", "unknown_object.value", "lambda: fail()"]
)
def test_unresolved_captures_remain_incomplete(
    analyze: Callable[[str], tuple[int, dict[str, Any]]], capture: str
) -> None:
    status, report = analyze(f"""
def factory():
    captured = {capture}
    router = Router()
    @router.get('/')
    def endpoint(): return captured
    return router
""")
    assert status == 1 and report["incomplete_operations"] == 1


def test_literal_aliases_and_contract_sequences_are_resolved(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
PREFIX = '/projects'
missing = Error(error=Missing, status=404, code='missing', title='Missing')
ERRORS = (missing,)
def factory():
    LocalRouter = Router
    prefix = PREFIX
    errors = [*ERRORS] + []
    router = LocalRouter(prefix=prefix, raises=errors)
    @router.get('/')
    def endpoint(): fail()
    return router
""")
    assert status == 0 and report["operations"][0]["complete"]
