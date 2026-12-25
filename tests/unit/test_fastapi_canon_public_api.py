import ast
import re
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from typing import NamedTuple

import pytest

_DOCS = Path(__file__).resolve().parents[2] / "docs"
_API = (_DOCS / "21-public-api.md").read_text(encoding="utf-8")


class _Import(NamedTuple):
    namespace: str
    names: tuple[str, ...]
    guides: str


def _documented_imports() -> Iterator[_Import]:
    section = _API.split("\n## Import paths\n", 1)[1].split("\n## ", 1)[0]
    for guides, code in re.findall(
        r"((?:^\[[^\n]*\n)+)\n```python\n(.*?)^```", section, re.MULTILINE | re.DOTALL
    ):
        for node in ast.parse(code).body:
            assert isinstance(node, ast.ImportFrom) and node.module
            names = tuple(alias.name for alias in node.names)
            yield _Import(node.module, names, guides)


_IMPORTS = tuple(_documented_imports())


@pytest.mark.parametrize(
    "namespace",
    [
        "fastapi_canon",
        "fastapi_canon.contracts",
        "fastapi_canon.diagnostics",
        "fastapi_canon.error",
        "fastapi_canon.integrations.database",
        "fastapi_canon.integrations.mcp",
        "fastapi_canon.integrations.opentelemetry",
        "fastapi_canon.integrations.webrtc",
        "fastapi_canon.logging",
        "fastapi_canon.websockets",
        "fastapi_canon.websockets.codegen.bindings",
        "fastapi_canon.websockets.testing",
    ],
)
def test_public_facade_matches_import_guide(namespace: str) -> None:
    documented = [
        name for path, names, _ in _IMPORTS if path == namespace for name in names
    ]
    assert sorted(documented) == sorted(import_module(namespace).__all__)


def test_public_imports_resolve_and_appear_in_the_linked_guides() -> None:
    assert _IMPORTS
    for namespace, imported, guides in _IMPORTS:
        module = import_module(namespace)
        names = set(imported)
        for name in names:
            assert hasattr(module, name), f"{namespace}.{name}"

        used: set[str] = set()
        for link in re.findall(r"\]\(([^)]+)\)", guides):
            path, _, anchor = link.partition("#")
            if path:
                text = (_DOCS / path).read_text(encoding="utf-8")
            else:
                heading = "## " + anchor.replace("-", " ").capitalize()
                text = _API.split(heading + "\n", 1)[1].split("\n## ", 1)[0]
            used.update(re.findall(r"\b\w+\b", text))
        assert names <= used, (namespace, names - used, guides)


def test_guide_examples_use_public_imports() -> None:
    public = {(namespace, name) for namespace, names, _ in _IMPORTS for name in names}
    examples: dict[tuple[str, str], Path] = {}
    for path in _DOCS.rglob("*.md"):
        if path.name.startswith("24-") or path.parent.name == "contributing":
            continue
        for statement in re.findall(
            r"^ *from fastapi_canon[.\w]* import (?:\([^)]+\)|[^\n]+)",
            path.read_text(encoding="utf-8"),
            re.MULTILINE,
        ):
            node = ast.parse(statement.strip()).body[0]
            assert isinstance(node, ast.ImportFrom) and node.module
            for alias in node.names:
                examples[node.module, alias.name] = path

    assert ("fastapi_canon", "Router") in examples
    assert {key: examples[key] for key in examples.keys() - public} == {}


@pytest.mark.parametrize(
    ("namespace", "removed"),
    [
        (
            "error",
            (
                "Error",
                "ErrorConfigurationError",
                "ErrorRegistry",
                "registry_scope",
                "resolved_registry",
            ),
        ),
        ("contracts", ("OPENAPI", "route_exporters", "export_contracts")),
    ],
)
def test_implementation_details_are_not_reexported(
    namespace: str, removed: tuple[str, ...]
) -> None:
    module = import_module(f"fastapi_canon.{namespace}")
    assert [name for name in removed if hasattr(module, name)] == []
