import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.generation import run_generate, save_contract

PYTHON = {
    "generator": "websockets",
    "language": "python",
    "output": "python/greeting_client",
    "package": "greeting_client",
    "client-name": "GreetingClient",
}
TYPESCRIPT = {
    "generator": "websockets",
    "output": "typescript",
    "client-name": "GreetingClient",
}


@pytest.fixture
def project(document: dict[str, Any], tmp_path: Path) -> Path:
    save_contract(
        tmp_path,
        "openrpc",
        {
            **document,
            "servers": [
                {
                    "name": "websocket",
                    "url": "{baseUrl}/ws",
                    "variables": {"baseUrl": {"default": "{baseUrl}"}},
                    "x-canon-transport": {
                        "type": "websocket",
                        "messageEncoding": "json",
                    },
                }
            ],
        },
    )
    return tmp_path


def test_a_saved_contract_generates_both_languages_without_an_application(
    project: Path,
) -> None:
    targets = {"python": PYTHON, "typescript": TYPESCRIPT}
    assert run_generate(project, targets, "--check") == 1
    assert not (project / "python").exists()
    assert run_generate(project, targets) == 0
    package = project / "python/greeting_client"
    assert "class GreetingClient:" in (package / "client.py").read_text("utf-8")
    assert "from greeting_client.models import" in (
        package / "namespaces/greeting.py"
    ).read_text("utf-8")
    client = (project / "typescript/client.ts").read_text("utf-8")
    assert "export class GreetingClient" in client
    assert run_generate(project, targets, "--check") == 0


def test_a_missing_contract_names_the_expected_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_generate(tmp_path, {"python": PYTHON}) == 2
    error = capsys.readouterr().err
    assert str(tmp_path.resolve() / "contracts" / "openrpc.json") in error


def test_regeneration_migrates_the_previous_manifest(project: Path) -> None:
    output = project / "python/greeting_client"
    legacy = output / ".rpcgen/manifest.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"files": ["obsolete.py"]}), encoding="utf-8")
    (output / "obsolete.py").touch()
    (output / "custom.py").touch()

    assert run_generate(project, {"python": PYTHON}, "--check") == 1
    assert legacy.is_file()
    assert run_generate(project, {"python": PYTHON}) == 0
    assert (output / ".canon-websockets-sdk.json").is_file()
    assert (output / "custom.py").is_file()
    assert not (output / "obsolete.py").exists()
    assert not legacy.exists()
    assert run_generate(project, {"python": PYTHON}, "--check") == 0


def test_targets_sharing_an_output_fail_before_writing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    targets = {"python": PYTHON, "web": {**TYPESCRIPT, "output": PYTHON["output"]}}
    assert run_generate(project, targets) == 2
    assert "must not overlap" in capsys.readouterr().err
    assert not (project / "python").exists()


def test_generation_without_jinja_names_the_missing_extra(project: Path) -> None:
    config = project / "fastapi-canon.toml"
    config.write_text(
        "[codegen]\nversion = 2\n[codegen.targets.python]\n"
        'generator = "websockets"\nlanguage = "python"\noutput = "sdk"\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "sys.modules['jinja2'] = None\n"
            "from fastapi_canon.codegen.cli import main\n"
            f"raise SystemExit(main(['--config', {str(config)!r}]))\n",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "fastapi-canon[codegen]" in result.stderr
    assert not (project / "sdk").exists()
