import subprocess

import pytest

from fastapi_canon.cli import main


@pytest.mark.parametrize("returncode", [-9, 3])
def test_configuration_process_that_dies_fails_the_run(
    monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    def died(command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, returncode, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", died)

    status = main(["generate", "--config", "first.toml", "--config", "second.toml"])

    assert status == 2
