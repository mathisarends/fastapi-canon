import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from fastapi_canon.cli import main
from fastapi_canon.codegen.generators import Rendering, TargetConfig


@pytest.mark.parametrize("constructor", [TargetConfig, Rendering])
def test_generator_extension_values_reject_positional_arguments(
    constructor: Callable[..., object],
) -> None:
    with pytest.raises(TypeError, match="positional"):
        constructor("first", "second")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    _write_project(tmp_path)
    return tmp_path


@pytest.fixture(scope="module")
def generated_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("generated")
    _write_project(root)
    result = _run(root)
    assert result.returncode == 0, result.stderr + result.stdout
    return root


@pytest.fixture
def generated_project(generated_template: Path, tmp_path: Path) -> Path:
    return shutil.copytree(generated_template, tmp_path / "project")


def test_generate_and_read_only_check_use_specialized_manifests(project: Path) -> None:
    generated = _run(project)
    assert generated.returncode == 0, generated.stderr + generated.stdout
    report = json.loads(generated.stdout)
    assert report["schema_version"] == 2
    assert [step["name"] for step in report["steps"]] == ["contracts", "streams", "rpc"]
    assert "private app output" not in generated.stdout + generated.stderr
    assert (project / "streams/.fastapi-canon-sse.json").is_file()
    assert (project / "rpc/.rpcgen/manifest.json").is_file()
    assert (project / "rpc/namespaces/projects.py").is_file()
    before = _artifacts(project)
    checked = _run(project, "--check")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert all(
        step["status"] == "current" for step in json.loads(checked.stdout)["steps"]
    )
    assert _artifacts(project) == before


@pytest.mark.parametrize(
    "target,filename", [("streams", "models.py"), ("rpc", "models.py")]
)
def test_diff_selects_one_target_and_preserves_all_files(
    generated_project: Path, target: str, filename: str
) -> None:
    path = generated_project / target / filename
    path.write_text(
        path.read_text(encoding="utf-8") + "# manual drift\n", encoding="utf-8"
    )
    before = _artifacts(generated_project)
    checked = _run(generated_project, "--diff", "--target", target)
    assert checked.returncode == 1, checked.stdout + checked.stderr
    report = json.loads(checked.stdout)
    assert [step["name"] for step in report["steps"]] == ["contracts", target]
    assert "manual drift" in report["steps"][1]["diff"]
    assert _artifacts(generated_project) == before


def test_contract_drift_blocks_clients_and_removes_stale_contract_on_generation(
    generated_project: Path,
) -> None:
    path = generated_project / "contracts/openapi.json"
    path.write_text("{}\n", encoding="utf-8")
    stale = generated_project / "contracts/webrtc.json"
    stale.write_text("{}\n", encoding="utf-8")
    before = _artifacts(generated_project)
    checked = _run(generated_project, "--diff")
    assert checked.returncode == 1
    report = json.loads(checked.stdout)
    assert report["steps"][0]["status"] == "drift"
    assert [step["status"] for step in report["steps"][1:]] == ["blocked", "blocked"]
    assert _artifacts(generated_project) == before
    assert _run(generated_project).returncode == 0
    assert not stale.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["openapi"].startswith("3.")


def test_offline_does_not_import_the_application(generated_project: Path) -> None:
    (generated_project / "application.py").write_text(
        "raise RuntimeError('do not import')\n", encoding="utf-8"
    )
    checked = _run(generated_project, "--offline", "--check")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert (generated_project / "rpc/client.py").is_file()


def test_external_commands_run_from_config_root_and_report_drift(project: Path) -> None:
    (project / "external.py").write_text(
        "import sys\nfrom pathlib import Path\np = Path('external-client.txt')\nif sys.argv[1] == 'generate':\n    p.write_text('generated')\nelse:\n    raise SystemExit(0 if p.read_text() == 'generated' else 1)\n",
        encoding="utf-8",
    )
    _external_config(project, "http", "external.py")
    assert _run(project).returncode == 0
    path = project / "external-client.txt"
    assert path.read_text() == "generated"
    path.write_text("drift")
    before = _artifacts(project)
    checked = _run(project, "--check", "--target", "http")
    assert checked.returncode == 1
    assert json.loads(checked.stdout)["steps"][-1]["status"] == "drift"
    assert _artifacts(project) == before


def test_external_error_does_not_hide_other_target_results(project: Path) -> None:
    (project / "failing.py").write_text("raise SystemExit(7)\n", encoding="utf-8")
    _external_config(project, "http", "failing.py")
    result = _run(project)
    assert result.returncode == 2
    steps = json.loads(result.stdout)["steps"]
    assert steps[-1]["status"] == "error"
    assert steps[1]["status"] == "updated"
    assert (project / "rpc/client.py").is_file()


def test_native_check_runs_native_targets_without_external_commands(
    project: Path,
) -> None:
    (project / "external.py").write_text(
        "from pathlib import Path\nPath('external-ran.txt').write_text('ran')\n",
        encoding="utf-8",
    )
    _external_config(project, "http", "external.py")

    assert _run(project, "--native").returncode == 0
    checked = _run(project, "--native", "--check")

    assert checked.returncode == 0, checked.stdout + checked.stderr
    steps = json.loads(checked.stdout)["steps"]
    assert [step["name"] for step in steps] == ["contracts", "streams", "rpc"]
    assert not (project / "external-ran.txt").exists()


def test_native_with_explicit_target_is_a_usage_error(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = _generate_from_config(
        project / "fastapi-canon.toml", "--native", "--target", "rpc"
    )

    assert result == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "error"
    assert report["steps"] == []
    assert not (project / "contracts").exists()


def test_native_without_native_targets_is_a_usage_error(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / "fastapi-canon.toml").write_text(
        '[codegen]\nversion = 2\napp = "application:create_app"\n'
        'contracts = "contracts"\n',
        encoding="utf-8",
    )
    _external_config(project, "http", "external.py")

    result = _generate_from_config(project / "fastapi-canon.toml", "--native")

    assert result == 2
    report = json.loads(capsys.readouterr().out)
    assert "no native generation targets" in report["error"]
    assert report["steps"] == []


def test_old_configuration_fails_before_writing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = project / "fastapi-canon.toml"
    path.write_text(
        path.read_text(encoding="utf-8").replace("version = 2", "version = 1"),
        encoding="utf-8",
    )
    result = _generate_from_config(path)
    assert result == 2
    assert (
        "version 1 domain SDK generation was removed"
        in json.loads(capsys.readouterr().out)["error"]
    )
    assert not (project / "contracts").exists()


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('generator = "sse"', 'generator = "missing"', "Unknown generator 'missing'"),
        (
            'client-name = "ProjectsClient"',
            'client-name = "ProjectsClient"\nstrict = true',
            "does not accept",
        ),
    ],
    ids=["unknown-generator", "foreign-generator-key"],
)
def test_generator_registry_rejects_targets_before_writing(
    project: Path, capsys: pytest.CaptureFixture[str], old: str, new: str, message: str
) -> None:
    path = project / "fastapi-canon.toml"
    path.write_text(
        path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8"
    )
    result = _generate_from_config(path)
    assert result == 2
    assert message in json.loads(capsys.readouterr().out)["error"]
    assert not (project / "contracts").exists()


def test_strict_sse_diagnostics_can_be_reviewed_before_any_generation(
    project: Path,
) -> None:
    application = project / "application.py"
    application.write_text(
        "from datetime import datetime\n"
        + application.read_text().replace(
            "async def events(project_id: int)",
            "async def events(project_id: int, since: datetime | None = None)",
        ),
        encoding="utf-8",
    )
    config = project / "fastapi-canon.toml"
    config.write_text(
        config.read_text().replace(
            "[codegen.targets.rpc]",
            'strict = true\ndiagnostics = "diagnostics.json"\n[codegen.targets.rpc]',
        ),
        encoding="utf-8",
    )
    failed = _run(project)
    assert failed.returncode == 2, failed.stdout + failed.stderr
    assert not (project / "contracts").exists()
    assert not (project / "streams").exists()
    diagnostics = json.loads((project / "diagnostics.json").read_text())["diagnostics"]
    assert diagnostics and all(not item["accepted"] for item in diagnostics)
    (project / "allowances.json").write_text(
        json.dumps(
            {
                "allow": [
                    {
                        "id": item["id"],
                        "reason": "Reviewed date-time format; the server validates it.",
                    }
                    for item in diagnostics
                ]
            }
        ),
        encoding="utf-8",
    )
    config.write_text(
        config.read_text().replace(
            "strict = true", 'strict = true\nallow-diagnostics = "allowances.json"'
        ),
        encoding="utf-8",
    )
    assert _run(project).returncode == 0
    accepted = json.loads((project / "diagnostics.json").read_text())["diagnostics"]
    assert accepted and all(item["accepted"] for item in accepted)
    before = _artifacts(project)
    assert _run(project, "--check").returncode == 0
    assert _artifacts(project) == before


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ('strict = "yes"', "strict must be a boolean"),
        ("include-operations = []", "unique nonempty IDs"),
        ('include-operations = ["events", "events"]', "unique nonempty IDs"),
        ("include-operations = [7]", "unique nonempty IDs"),
        (
            'diagnostics = "contracts/openapi.json"',
            "outside inputs and generated outputs",
        ),
        ('diagnostics = "streams/models.py"', "outside inputs and generated outputs"),
        ('diagnostics = "fastapi-canon.toml"', "outside inputs and generated outputs"),
        (
            'diagnostics = "allowances.json"\nallow-diagnostics = "allowances.json"',
            "outside inputs and generated outputs",
        ),
    ],
)
def test_invalid_sse_options_fail_without_writes(
    project: Path, options: str, error: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = project / "fastapi-canon.toml"
    config.write_text(
        config.read_text().replace(
            "[codegen.targets.rpc]", options + "\n[codegen.targets.rpc]"
        ),
        encoding="utf-8",
    )
    before = _artifacts(project)
    assert _generate_from_config(config) == 2
    assert error in json.loads(capsys.readouterr().out)["error"]
    assert _artifacts(project) == before


def test_sse_selection_never_hides_live_contract_drift(generated_project: Path) -> None:
    schema = json.loads((generated_project / "contracts/openapi.json").read_text())
    operation = schema["paths"]["/projects/{project_id}/events"]["get"]["operationId"]
    config = generated_project / "fastapi-canon.toml"
    config.write_text(
        config.read_text().replace(
            "[codegen.targets.rpc]",
            f"include-operations = [{json.dumps(operation)}]\n[codegen.targets.rpc]",
        ),
        encoding="utf-8",
    )
    assert _run(generated_project).returncode == 0
    app = generated_project / "application.py"
    app.write_text(
        app.read_text().replace('title="Projects"', 'title="Changed"'), encoding="utf-8"
    )
    checked = _run(generated_project, "--check", "--target", "streams")
    assert checked.returncode == 1
    assert json.loads(checked.stdout)["steps"][-1]["status"] == "blocked"


def test_native_preflight_failure_leaves_contracts_and_clients_unwritten(
    project: Path,
) -> None:
    with (project / "fastapi-canon.toml").open("a", encoding="utf-8") as file:
        file.write(
            '\n[codegen.targets.video]\ngenerator = "webrtc"\noutput = "video"\n'
        )
    result = _run(project)
    assert result.returncode == 2
    assert "registered webrtc contract" in json.loads(result.stdout)["error"]
    assert not (project / "contracts").exists()
    assert not (project / "streams").exists()
    assert not (project / "rpc").exists()


def test_specialized_ownership_removes_stale_files_and_preserves_handwritten_files(
    generated_project: Path,
) -> None:
    output = generated_project / "streams"
    manifest = output / ".fastapi-canon-sse.json"
    value = json.loads(manifest.read_text(encoding="utf-8"))
    value["files"].append("obsolete.py")
    manifest.write_text(json.dumps(value), encoding="utf-8")
    stale = output / "obsolete.py"
    stale.write_text("# obsolete\n", encoding="utf-8")
    handwritten = output / "notes.txt"
    handwritten.write_text("keep me", encoding="utf-8")
    before = _artifacts(generated_project)
    assert _run(generated_project, "--check", "--target", "streams").returncode == 1
    assert _artifacts(generated_project) == before
    assert _run(generated_project, "--target", "streams").returncode == 0
    assert not stale.exists()
    assert handwritten.read_text(encoding="utf-8") == "keep me"


def test_offline_webrtc_target_generates_and_checks_specialized_client(
    tmp_path: Path,
) -> None:
    root = Path(__file__).parents[3]
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    (contracts / "webrtc.json").write_bytes(
        (root / "examples/webrtc/practice/contract.json").read_bytes()
    )
    (tmp_path / "fastapi-canon.toml").write_text(
        '[codegen]\nversion = 2\napp = "unused:app"\n[codegen.targets.video]\ngenerator = "webrtc"\noutput = "video"\n',
        encoding="utf-8",
    )
    result = _run(tmp_path, "--offline")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "video/client.ts").is_file()
    assert (tmp_path / "video/.fastapi-webrtc.json").is_file()
    (contracts / "openapi.json").write_text("{", encoding="utf-8")
    with (tmp_path / "fastapi-canon.toml").open("a", encoding="utf-8") as config:
        config.write(
            '[codegen.targets.streams]\ngenerator = "sse"\noutput = "streams"\n'
        )
    checked = _run(tmp_path, "--offline", "--check", "--target", "video")
    assert checked.returncode == 0, checked.stdout + checked.stderr


def _write_project(root: Path) -> None:
    example = Path(__file__).parents[3] / "examples/canonical_errors"
    (root / "application.py").write_text(
        "print('private app output')\n"
        + (example / "app.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (root / "fastapi-canon.toml").write_text(
        """[codegen]
version = 2
app = "application:create_app"
contracts = "contracts"
[codegen.targets.streams]
generator = "sse"
language = "python"
output = "streams"
[codegen.targets.rpc]
generator = "websockets"
language = "python"
output = "rpc"
package = "rpc"
client-name = "ProjectsClient"
""",
        encoding="utf-8",
    )


def _external_config(project: Path, name: str, script: str) -> None:
    with (project / "fastapi-canon.toml").open("a", encoding="utf-8") as file:
        file.write(
            f'\n[codegen.targets.{name}]\ngenerator = "external"\n'
            f"generate-command = {json.dumps([sys.executable, script, 'generate'])}\n"
            f"check-command = {json.dumps([sys.executable, script, 'check'])}\n"
            "timeout-seconds = 120\n"
        )


def _generate_from_config(config: Path, *arguments: str) -> int:
    return main(["generate", "--format", "json", "--config", str(config), *arguments])


def _run(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "generate",
            "--format",
            "json",
            *arguments,
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _artifacts(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
