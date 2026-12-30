import subprocess
import sys
from pathlib import Path

import pytest

_EXAMPLE = """
from dataclasses import dataclass
from fastapi_canon import Background, Application, Lease, Worker

@dataclass
class Settings:
    workers: int
    poll: float
    interval: float | None
    label: str

jobs = Background(settings=Settings)

async def claim() -> str | None:
    return None

async def renew(item: object) -> bool:
    return True

@jobs.consume(
    claim,
    concurrency=jobs.settings.workers,
    poll_seconds=jobs.settings.poll,
    lease=Lease(renew, ttl_seconds=jobs.settings.poll),
)
async def consume(item: str) -> None:
    pass

@jobs.every(seconds=jobs.settings.interval)
async def refresh() -> None:
    pass

worker = Worker("runner", background=[jobs], grace_seconds=jobs.settings.poll)
application = Application(
    "api", background=[jobs, Background()], grace_seconds=jobs.settings.poll
)
"""


@pytest.mark.parametrize("checker", ["ty", "pyright"])
def test_background_settings_type_checks(tmp_path: Path, checker: str) -> None:
    sample = tmp_path / "consumer.py"
    command = [sys.executable, "-m", checker]
    if checker == "ty":
        command.extend(["check", "--output-format", "concise"])
    else:
        command.extend(["--pythonpath", sys.executable])
    sample.write_text(_EXAMPLE, encoding="utf-8")
    valid = subprocess.run(
        [*command, str(sample)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert valid.returncode == 0, valid.stdout + valid.stderr
    example = (
        _EXAMPLE.replace("settings.workers", "settings.misspelled")
        .replace("seconds=jobs.settings.interval", "seconds=jobs.settings.label")
        .replace("renew(item: object)", "renew(item: bytes)")
    )
    sample.write_text(example, encoding="utf-8")
    invalid = subprocess.run(
        [*command, str(sample)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    errors = invalid.stdout + invalid.stderr
    assert invalid.returncode == 1, errors
    assert "misspelled" in errors
    assert "str" in errors and "float" in errors
    assert "bytes" in errors
