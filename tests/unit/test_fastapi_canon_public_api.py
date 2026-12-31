import ast
import re
import subprocess
import sys
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from typing import NamedTuple

import pytest

from fastapi_canon import integrations, testing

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


def test_public_names_have_one_short_import_path() -> None:
    names = [name for _, group, _ in _IMPORTS for name in group]
    assert len(names) == len(set(names))
    assert all(path.count(".") <= 3 for path, _, _ in _IMPORTS)


def test_infrastructure_and_test_entry_points() -> None:
    assert not hasattr(integrations, "__all__")
    assert set(testing.__all__) == {
        "InMemorySocketFactory",
        "Services",
        "SocketFaults",
        "WebSocketTestClient",
        "running",
    }


def test_application_imports_do_not_load_unrelated_integrations() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys\n"
            "from fastapi_canon import Application, Router\n"
            "Application().build()\n"
            "assert 'fastapi_canon.integrations.logging' not in sys.modules\n"
            "from fastapi_canon.integrations.logging import Logging\n"
            "from fastapi_canon.testing import running\n"
            "assert not {'fastapi_canon.integrations.database', 'fastapi_canon.integrations.mcp', "
            "'fastapi_canon.integrations.opentelemetry', 'fastapi_canon.integrations.webrtc', "
            "'fastapi_canon.websockets.testing', 'pydantic_settings', 'sqlalchemy', "
            "'fastmcp', 'alembic', 'jinja2'} & sys.modules.keys()",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_pylint_finds_every_documented_import(tmp_path: Path) -> None:
    module = tmp_path / "imports.py"
    module.write_text(
        "\n".join(
            f"from {namespace} import {', '.join(names)}"
            for namespace, names, _ in _IMPORTS
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pylint",
            "--rcfile=",
            "--disable=all",
            "--enable=import-error,no-name-in-module",
            str(module),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "namespace",
    [
        "fastapi_canon",
        "fastapi_canon.contracts",
        "fastapi_canon.diagnostics",
        "fastapi_canon.error",
        "fastapi_canon.integrations.logging",
        "fastapi_canon.integrations.database",
        "fastapi_canon.integrations.mcp",
        "fastapi_canon.integrations.opentelemetry",
        "fastapi_canon.integrations.webrtc",
        "fastapi_canon.integrations.settings",
        "fastapi_canon.testing",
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


def test_repository_has_no_examples_directory() -> None:
    files = subprocess.check_output(
        ["git", "ls-files", "-co", "--exclude-standard", "--", "examples"],
        cwd=_DOCS.parent,
        timeout=10,
    )
    assert not files, files.decode()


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
        ("diagnostics", ("CheckContext", "FeatureCheck")),
        (
            "integrations",
            (
                "AlembicMigrations",
                "Database",
                "Logging",
                "Telemetry",
                "Mcp",
                "WebRTC",
                "Settings",
            ),
        ),
        (
            "integrations.database",
            (
                "AlembicMigrations",
                "run_migrations",
                "run_alembic_environment",
                "MigrationError",
                "InstalledDatabase",
                "installed_database",
            ),
        ),
        ("integrations.mcp", ("McpScope",)),
        (
            "logging",
            (
                "Logging",
                "Redaction",
                "RequestLogging",
                "log_context",
                "uvicorn_config",
                "register_secrets",
            ),
        ),
        (
            "websockets.testing",
            ("InMemorySocketFactory", "SocketFaults", "WebSocketTestClient"),
        ),
    ],
)
def test_implementation_details_are_not_reexported(
    namespace: str, removed: tuple[str, ...]
) -> None:
    module = import_module(f"fastapi_canon.{namespace}")
    assert [name for name in removed if hasattr(module, name)] == []
