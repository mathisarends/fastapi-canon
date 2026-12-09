import json
import subprocess
import sys
from pathlib import Path

import pytest

_SELECTOR = Path(__file__).resolve().parents[2] / "scripts/select_ci_checks.py"
_FULL = {
    "static",
    "types",
    "clients",
    "python",
    "postgres",
    "telemetry",
    "browser",
    "dependencies",
    "full",
}


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["docs/01-start.md", "examples/sse/README.md", "README.md"], set()),
        (["tests/unit/error/test_error.py"], {"static", "types", "python"}),
        (
            ["tests/integration/integrations/database/test_cli.py"],
            {"static", "types", "python", "postgres"},
        ),
        (["tests/browser/webrtc/practice.spec.ts"], {"static", "clients", "browser"}),
        (["tests/typescript/app-sdk/http.mjs"], {"static", "clients", "python"}),
        (
            ["fastapi_canon/codegen/config.py", "docs/config.md"],
            {"static", "types", "python", "clients", "browser"},
        ),
        (
            ["tests/unit/error/test_error.py", "tests/browser/webrtc/page.ts"],
            {"static", "types", "python", "clients", "browser"},
        ),
        (
            ["tests/fixtures/sse/generated/index.ts", "uv.lock"],
            _FULL - {"full"},
        ),
        (["tests/fixtures/new_input", "docs/moved.md"], _FULL),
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
