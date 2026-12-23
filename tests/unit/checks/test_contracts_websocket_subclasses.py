import json
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

import fastapi_canon.cli as canon_cli

PRELUDE = """
from fastapi_canon import Error, Router, WebSocketNamespace

raise RuntimeError('Source must never be imported')

class Missing(Exception): pass
missing = Error(error=Missing, status=404, code='missing', title='Missing')

router = Router()
@router.get('/health')
def health(): return {'ok': True}
"""


@pytest.fixture
def analyze(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Callable[[str], tuple[int, dict[str, Any]]]:
    def run(source: str) -> tuple[int, dict[str, Any]]:
        (tmp_path / "api.py").write_text(
            dedent(PRELUDE) + dedent(source), encoding="utf-8"
        )
        status = canon_cli.main(
            [
                "check",
                "errors",
                str(tmp_path),
                "--strict",
                "--require-complete",
                "--format",
                "json",
            ]
        )
        return status, json.loads(capsys.readouterr().out)

    return run


@pytest.mark.parametrize(
    ("declaration", "exception", "catalog", "expected"),
    [
        ("", "Missing", "", "CAN002"),
        ("", "Missing", "feature = Feature(name='api', errors=[missing])", "CAN001"),
        ("raises=[missing]", "Missing", "", None),
        ("raises=[missing]", "Other", "", "CAN002"),
    ],
)
def test_websocket_subclass_operations_cannot_hide_behind_a_complete_http_operation(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
    declaration: str,
    exception: str,
    catalog: str,
    expected: str | None,
) -> None:
    status, report = analyze(f'''
from fastapi_canon import Feature
{catalog}
class ProjectChannel(WebSocketNamespace):
    """Application channel name."""
    pass

class ChildChannel(ProjectChannel): pass
Alias = ChildChannel
channel = Alias('projects', {declaration})
class Other(Exception): pass

@channel.method
def find(): raise {exception}()
''')
    health, websocket = report["operations"]
    assert health["function"] == "api.health" and health["complete"]
    assert websocket["function"] == "api.find" and websocket["transport"] == "websocket"
    assert websocket["complete"] and report["incomplete_operations"] == 0
    assert [item["code"] for item in websocket["diagnostics"]] == (
        [expected] if expected else []
    )
    assert status == int(expected is not None)


@pytest.mark.parametrize(
    "classes",
    [
        pytest.param(
            "class ProjectChannel(WebSocketNamespace):\n    def __init__(self, name): pass",
            id="custom-init",
        ),
        pytest.param(
            "class ProjectChannel(WebSocketNamespace):\n    def method(self, function): return function",
            id="overridden-method",
        ),
        pytest.param(
            "class ProjectChannel(WebSocketNamespace):\n    method = custom_method",
            id="replaced-method",
        ),
        pytest.param(
            "@decorate\nclass ProjectChannel(WebSocketNamespace): pass",
            id="class-decorator",
        ),
        pytest.param(
            "class ProjectChannel(WebSocketNamespace, metaclass=Meta): pass",
            id="metaclass",
        ),
        pytest.param(
            "class ProjectChannel[T](WebSocketNamespace): pass", id="type-parameter"
        ),
        pytest.param(
            "class ProjectChannel(WebSocketNamespace[int]): pass", id="subscripted-base"
        ),
        pytest.param(
            "class ProjectChannel(Mixin, WebSocketNamespace): pass", id="mixin"
        ),
        pytest.param(
            "class ParentChannel(WebSocketNamespace):\n    def method(self, function): return function\nclass ProjectChannel(ParentChannel): pass",
            id="customized-parent",
        ),
        pytest.param(
            "class ParentChannel(ProjectChannel): pass\nclass ProjectChannel(ParentChannel, WebSocketNamespace): pass",
            id="inheritance-cycle",
        ),
    ],
)
def test_customized_websocket_subclasses_remain_visible_and_incomplete(
    analyze: Callable[[str], tuple[int, dict[str, Any]]], classes: str
) -> None:
    status, report = analyze(f"""
{classes}
channel = ProjectChannel('projects', raises=[missing])
@channel.method(raises=[missing])
def find(): raise Missing()
""")
    health, websocket = report["operations"]
    assert health["complete"]
    assert status == 1 and report["incomplete_operations"] == 1
    assert not websocket["complete"] and websocket["transport"] == "websocket"
    assert [item["code"] for item in websocket["diagnostics"]] == ["CAN003"]
    assert "subclass" in websocket["diagnostics"][0]["message"]
    assert report["contract_gaps"] == 0


def test_imported_websocket_subclass_uses_channel_and_method_contracts(
    analyze: Callable[[str], tuple[int, dict[str, Any]]], tmp_path: Path
) -> None:
    (tmp_path / "namespaces.py").write_text(
        "from fastapi_canon import WebSocketNamespace as Base\n"
        "class ProjectChannel(Base): pass\n",
        encoding="utf-8",
    )
    status, report = analyze("""
from namespaces import ProjectChannel
channel = ProjectChannel('projects', raises=[missing])
@channel.method
def find(): raise Missing()
""")
    assert status == 0 and report["contract_gaps"] == 0
    assert report["operations"][1]["complete"]


def test_websocket_subclass_method_contract_covers_its_error(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
class ProjectChannel(WebSocketNamespace): pass
channel = ProjectChannel('projects')
@channel.method(raises=[missing])
def find(): raise Missing()
""")
    assert status == 0 and report["operations"][1]["diagnostics"] == []


@pytest.mark.parametrize("reexport", [False, True])
def test_uncertain_imported_base_prevents_a_complete_websocket_report(
    analyze: Callable[[str], tuple[int, dict[str, Any]]], tmp_path: Path, reexport: bool
) -> None:
    declaration = (
        "from fastapi_canon import WebSocketNamespace\n"
        "class ProjectChannel(WebSocketNamespace): pass\n"
    )
    if reexport:
        (tmp_path / "channel_base.py").write_text(declaration, encoding="utf-8")
        declaration = "from channel_base import ProjectChannel\n"
    (tmp_path / "namespaces.py").write_text(
        declaration + "if configured: setting = True\n",
        encoding="utf-8",
    )
    status, report = analyze("""
from namespaces import ProjectChannel
class ChildChannel(ProjectChannel): pass
channel = ChildChannel('projects')
@channel.method
def find(): raise Missing()
""")
    websocket = report["operations"][1]
    assert status == 1 and not websocket["complete"]
    assert report["contract_gaps"] == 0
    assert "CAN003" in [item["code"] for item in websocket["diagnostics"]]


@pytest.mark.parametrize("customized", [False, True])
def test_websocket_subclasses_inside_supported_local_factories(
    analyze: Callable[[str], tuple[int, dict[str, Any]]], customized: bool
) -> None:
    body = "def __init__(self, name, **kwargs): pass" if customized else "pass"
    status, report = analyze(f"""
class ProjectChannel(WebSocketNamespace):
    {body}
def create_channel():
    channel = ProjectChannel('projects', raises=[missing])
    @channel.method
    def find(): raise Missing()
    return channel
""")
    websocket = report["operations"][1]
    assert websocket["function"] == "api.create_channel.<locals>.find"
    assert (
        websocket["transport"] == "websocket"
        and websocket["complete"] is not customized
    )
    assert status == int(customized)


def test_unrelated_method_decorators_still_do_not_count_as_websocket(
    analyze: Callable[[str], tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
class Registry:
    def method(self, function): return function
class CustomRegistry(Registry): pass
channel = CustomRegistry()
@channel.method
def find(): raise Missing()
""")
    assert status == 0
    assert [item["function"] for item in report["operations"]] == ["api.health"]
