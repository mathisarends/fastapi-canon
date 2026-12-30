import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.fixtures.generation import run_generate, save_contract

PYTHON = {
    "transports": ["websocket"],
    "language": "python",
    "output": "python",
    "package": "projects_client",
    "client-name": "ProjectsClient",
}
TYPESCRIPT = {
    "transports": ["websocket"],
    "output": "typescript",
    "client-name": "ProjectsClient",
}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    source = (
        Path(__file__).parents[3] / "examples/canonical_errors/contracts/openrpc.json"
    )
    save_contract(tmp_path, "openrpc", json.loads(source.read_bytes()))
    return tmp_path


def test_a_saved_contract_generates_both_languages_without_an_application(
    project: Path,
) -> None:
    targets = {"python": PYTHON, "typescript": TYPESCRIPT}
    assert run_generate(project, targets, "--check") == 1
    assert not (project / "python").exists()
    assert run_generate(project, targets) == 0
    package = project / "python/projects_client"
    assert "class ProjectsClient:" in (package / "client.py").read_text("utf-8")
    assert (package / "projects/models.py").is_file()
    assert (package / "projects/errors.py").is_file()
    client = (project / "typescript/src/client.ts").read_text("utf-8")
    assert "export interface ProjectsClient" in client
    assert run_generate(project, targets, "--check") == 0


@pytest.mark.parametrize("field", ["x-canon-code", "x-canon-problem-type"])
def test_saved_problem_identity_must_match_the_referenced_schema(
    project: Path, field: str, capsys: pytest.CaptureFixture[str]
) -> None:
    document = json.loads((project / "contracts/openrpc.json").read_bytes())
    document["methods"][0]["errors"][0][field] = "unrelated"
    save_contract(project, "openrpc", document)
    assert run_generate(project, {"typescript": TYPESCRIPT}) == 2
    assert (
        "Conflicting problem identity for WebSocket projects.cancel"
        in capsys.readouterr().err
    )
    assert not (project / "typescript").exists()


def test_a_missing_contract_names_the_expected_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_generate(tmp_path, {"python": PYTHON}) == 2
    error = capsys.readouterr().err
    assert str(tmp_path.resolve() / "contracts" / "openrpc.json") in error


def test_regeneration_migrates_the_previous_manifest(project: Path) -> None:
    output = project / "python/projects_client"
    legacy = output / ".rpcgen/manifest.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"files": ["obsolete.py"]}), encoding="utf-8")
    (output / "obsolete.py").touch()
    (output / "custom.py").touch()

    assert run_generate(project, {"python": PYTHON}, "--check") == 1
    assert legacy.is_file()
    assert run_generate(project, {"python": PYTHON}) == 0
    assert (output / ".canon-app-sdk.json").is_file()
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


@pytest.mark.parametrize("dependency", ["jinja2", "ruff"])
def test_generation_names_the_missing_extra(project: Path, dependency: str) -> None:
    config = project / "fastapi-canon.toml"
    config.write_text(
        "[codegen]\nversion = 2\n[codegen.targets.python]\n"
        'transports = ["websocket"]\nlanguage = "python"\noutput = "sdk"\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            f"sys.modules[{dependency!r}] = None\n"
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
