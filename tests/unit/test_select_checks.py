import json
import subprocess
import sys
from pathlib import Path

import pytest

_SELECTOR = Path(__file__).resolve().parents[2] / "scripts/select_checks.py"
_FULL = {
    "static",
    "types",
    "clients",
    "python",
    "postgres",
    "telemetry",
    "dependencies",
    "full",
}


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        pytest.param(
            ["reference-service/pyproject.toml"],
            _FULL - {"full"},
            id="reference-dependencies",
        ),
        pytest.param(["README.md"], {"static"}, id="readme"),
        pytest.param(["AGENTS.md"], {"static"}, id="agent-instructions"),
        pytest.param([".smelt/ruff.toml"], {"static"}, id="shared-policy"),
        pytest.param(["docs/01-start.md"], {"static"}, id="first-guide"),
        pytest.param(["docs/12-mcp.md"], {"static"}, id="mcp-guide"),
        pytest.param(["docs/sse/01-clients.md"], {"static"}, id="nested-guide"),
        pytest.param(
            ["CHANGELOG.md", "examples/sse/README.md", "LICENSE"],
            set(),
            id="unchecked-docs",
        ),
        pytest.param(
            ["tests/unit/error/test_error.py"],
            {"static", "types", "python"},
            id="unit-test",
        ),
        pytest.param(
            ["tests/integration/integrations/database/test_cli.py"],
            {"static", "types", "python", "postgres"},
            id="database-test",
        ),
        pytest.param(
            ["fastapi_canon/websockets/codegen/python.py"],
            {"static", "types", "python", "clients"},
            id="websocket-codegen",
        ),
        pytest.param(
            ["tests/typescript/app-sdk/http.mjs"],
            {"static", "clients", "python"},
            id="typescript-test",
        ),
        pytest.param(
            ["fastapi_canon/codegen/config.py", "docs/config.md"],
            {"static", "types", "python", "clients"},
            id="codegen-and-docs",
        ),
        pytest.param(
            ["tests/unit/error/test_error.py", "tests/typescript/app-sdk/http.mjs"],
            {"static", "types", "python", "clients"},
            id="python-and-typescript-tests",
        ),
        pytest.param(
            ["tests/fixtures/sse/generated/index.ts", "uv.lock"],
            _FULL - {"full"},
            id="generated-client-and-lockfile",
        ),
        pytest.param(
            ["tests/fixtures/new_input", "docs/moved.md"], _FULL, id="unknown-path"
        ),
    ],
)
def test_pr_diff_selects_affected_checks(paths: list[str], expected: set[str]) -> None:
    result = subprocess.run(
        [sys.executable, str(_SELECTOR)],
        input=b"\0".join(path.encode() for path in paths) + b"\0",
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert set(json.loads(result.stdout)) == expected


def test_full_ci_runs_every_gate_without_a_diff() -> None:
    output = subprocess.check_output(
        [sys.executable, str(_SELECTOR), "--full"], timeout=10
    )
    assert set(json.loads(output)) == _FULL
