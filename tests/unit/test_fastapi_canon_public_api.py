import ast
import json
import re
import subprocess
import sys
from importlib import import_module
from pathlib import Path

import pytest

from fastapi_canon import integrations, testing

_ROOT = Path(__file__).resolve().parents[2]
_IMPORTS: dict[str, list[str]] = json.loads(
    (_ROOT / "tests/fixtures/public_api.json").read_text("utf-8")
)


def test_public_names_have_one_short_import_path() -> None:
    names = [name for group in _IMPORTS.values() for name in group]
    assert len(names) == len(set(names))
    assert all(path.count(".") <= 3 for path in _IMPORTS)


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


def test_pylint_finds_every_public_import(tmp_path: Path) -> None:
    module = tmp_path / "imports.py"
    module.write_text(
        "\n".join(
            f"from {namespace} import {', '.join(names)}"
            for namespace, names in _IMPORTS.items()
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
def test_public_facade_matches_contract(namespace: str) -> None:
    assert _IMPORTS[namespace] == sorted(import_module(namespace).__all__)


@pytest.mark.parametrize(("namespace", "names"), _IMPORTS.items())
def test_public_imports_resolve(namespace: str, names: list[str]) -> None:
    module = import_module(namespace)
    assert names
    assert all(hasattr(module, name) for name in names)


def test_repository_has_no_examples_directory() -> None:
    files = subprocess.check_output(
        ["git", "ls-files", "-co", "--exclude-standard", "--", "examples"],
        cwd=_ROOT,
        timeout=10,
    )
    assert not files, files.decode()


def test_guide_examples_use_public_imports() -> None:
    public = {
        (namespace, name) for namespace, names in _IMPORTS.items() for name in names
    }
    examples: dict[tuple[str, str], Path] = {}
    for path in [_ROOT / "README.md", *(_ROOT / "docs").glob("*.md")]:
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
