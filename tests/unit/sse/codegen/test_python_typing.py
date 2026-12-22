import json
import re
import subprocess
import sys
from pathlib import Path


def test_python_client_rejects_invalid_calls_and_preserves_narrowing(tmp_path):
    root = Path(__file__).parents[4]
    fixture = root / "tests/unit/sse/typing/client_usage.py"
    expected = re.findall(r"pyright: ignore\[(\w+)", fixture.read_text())
    (tmp_path / "client_usage.py").write_text(fixture.read_text(), encoding="utf-8")
    config = tmp_path / "pyrightconfig.json"
    config.write_text(
        json.dumps(
            {
                "include": ["client_usage.py"],
                "extraPaths": [str(root)],
                "typeCheckingMode": "strict",
                "reportUnnecessaryTypeIgnoreComment": "error",
                "pythonVersion": "3.12",
            }
        )
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pyright",
            "--project",
            str(config),
            "--pythonpath",
            sys.executable,
            "--outputjson",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    report = json.loads(result.stdout)
    assert report["generalDiagnostics"] == [], report
    assert result.returncode == 0, result.stdout + result.stderr
    assert expected == [
        "reportCallIssue",
        "reportArgumentType",
        "reportCallIssue",
        "reportAttributeAccessIssue",
    ]
