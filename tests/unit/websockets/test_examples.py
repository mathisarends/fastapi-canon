import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parents[3] / "examples/websockets"
EXAMPLES = tuple(
    path for path in sorted(_ROOT.glob("*.py")) if path.name != "__init__.py"
)
GENERATED = tuple(sorted(_ROOT.glob("*/fastapi-canon.toml")))


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda path: path.name)
def test_example_runs(example: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(example)],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0


@pytest.mark.parametrize("config", GENERATED, ids=lambda path: path.parent.name)
def test_generated_client_examples_match_their_source(config: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "generate",
            "--config",
            str(config),
            "--check",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
