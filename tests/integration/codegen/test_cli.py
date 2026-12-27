import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from fastapi_canon.cli import main
from fastapi_canon.codegen import Rendering, TargetConfig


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


def test_generate_and_read_only_check_use_the_same_sdk_manifest(project: Path) -> None:
    generated = _run(project)
    assert generated.returncode == 0, generated.stderr + generated.stdout
    report = json.loads(generated.stdout)
    assert report["schema_version"] == 2
    assert [step["name"] for step in report["steps"]] == [
        "contracts",
        "streams",
        "websocket",
    ]
    assert "private app output" not in generated.stdout + generated.stderr
    assert (project / "streams/.canon-app-sdk.json").is_file()
    assert (project / "websocket/.canon-app-sdk.json").is_file()
    assert (project / "websocket/projects/client.py").is_file()
    before = _artifacts(project)
    checked = _run(project, "--check")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert all(
        step["status"] == "current" for step in json.loads(checked.stdout)["steps"]
    )
    assert _artifacts(project) == before


@pytest.mark.parametrize(
    "target,filename",
    [("streams", "projects/models.py"), ("websocket", "projects/models.py")],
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


def test_diff_explains_line_ending_only_contract_drift(generated_project: Path) -> None:
    path = generated_project / "contracts/openapi.json"
    crlf = path.read_bytes().replace(b"\n", b"\r\n")
    path.write_bytes(crlf)

    checked = _run(generated_project, "--diff")

    assert checked.returncode == 1
    diff = json.loads(checked.stdout)["steps"][0]["diff"]
    assert "openapi.json" in diff
    assert "line endings" in diff and "LF" in diff
    assert path.read_bytes() == crlf


def test_contract_drift_blocks_clients_and_removes_stale_contract_on_generation(
    generated_project: Path,
) -> None:
    path = generated_project / "contracts/openapi.json"
    path.write_text("{}\n", encoding="utf-8")
    before = _artifacts(generated_project)
    checked = _run(generated_project, "--diff")
    assert checked.returncode == 1
    report = json.loads(checked.stdout)
    assert report["steps"][0]["status"] == "drift"
    assert [step["status"] for step in report["steps"][1:]] == ["blocked", "blocked"]
    assert _artifacts(generated_project) == before
    _remove_websocket(generated_project)
    config = generated_project / "fastapi-canon.toml"
    config.write_text(
        config.read_text(encoding="utf-8").partition("[codegen.targets.websocket]")[0],
        encoding="utf-8",
    )
    assert _run(generated_project).returncode == 0
    assert not (generated_project / "contracts/openrpc.json").exists()
    assert json.loads(path.read_text(encoding="utf-8"))["openapi"].startswith("3.")


def test_offline_does_not_import_the_application(generated_project: Path) -> None:
    (generated_project / "application.py").write_text(
        "raise RuntimeError('do not import')\n", encoding="utf-8"
    )
    checked = _run(generated_project, "--offline", "--check")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert (generated_project / "websocket/client.py").is_file()


def test_generator_with_a_missing_import_names_the_module(project: Path) -> None:
    (project / "broken_generator.py").write_text(
        "import absent_dependency\n", encoding="utf-8"
    )
    metadata = project / "broken_generator-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: broken-generator\nVersion: 1.0\n",
        encoding="utf-8",
    )
    (metadata / "entry_points.txt").write_text(
        "[fastapi_canon.generators]\nbroken = broken_generator:GENERATOR\n",
        encoding="utf-8",
    )
    with (project / "fastapi-canon.toml").open("a", encoding="utf-8") as config:
        config.write(
            '\n[codegen.targets.docs]\ngenerator = "broken"\noutput = "docs"\n'
        )

    generated = _run(project)

    assert generated.returncode == 2
    error = json.loads(generated.stdout)["error"]
    assert "Cannot load generator 'broken'" in error
    assert "No module named 'absent_dependency'" in error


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
    assert (project / "websocket/client.py").is_file()


def test_named_targets_skip_unselected_external_commands(
    project: Path,
) -> None:
    (project / "external.py").write_text(
        "from pathlib import Path\nPath('external-ran.txt').write_text('ran')\n",
        encoding="utf-8",
    )
    _external_config(project, "http", "external.py")

    selection = ("--target", "streams", "--target", "websocket")
    assert _run(project, *selection).returncode == 0
    checked = _run(project, *selection, "--check")

    assert checked.returncode == 0, checked.stdout + checked.stderr
    steps = json.loads(checked.stdout)["steps"]
    assert [step["name"] for step in steps] == ["contracts", "streams", "websocket"]
    assert not (project / "external-ran.txt").exists()


def test_removed_native_flag_is_a_usage_error(project: Path) -> None:
    result = _run(project, "--native")
    assert result.returncode == 2
    assert "--native" in result.stderr
    assert not (project / "contracts").exists()


def test_selection_rejects_an_unknown_target_before_writing(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = _generate_from_config(
        project / "fastapi-canon.toml", "--target", "streams", "--target", "other"
    )
    assert result == 2
    report = json.loads(capsys.readouterr().out)
    assert "Unknown generation target" in report["error"]
    assert "other" in report["error"]
    assert "streams" in report["error"] and "websocket" in report["error"]
    assert report["steps"] == []
    assert not (project / "contracts").exists()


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
        (
            'transports = ["sse"]',
            'generator = "missing"',
            "Unknown generator 'missing'",
        ),
        (
            'client-name = "ProjectsClient"',
            'client-name = "ProjectsClient"\npackage-name = "not-python"',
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
        "from datetime import date\n"
        + application.read_text().replace(
            "async def events(project: Inject[Project])",
            "async def events(project: Inject[Project], since: date | None = None)",
        ),
        encoding="utf-8",
    )
    config = project / "fastapi-canon.toml"
    config.write_text(
        config.read_text().replace(
            "[codegen.targets.websocket]",
            'strict = true\ndiagnostics = "diagnostics.json"\n[codegen.targets.websocket]',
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
                        "reason": "The server validates the date format.",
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
    report = project / "diagnostics.json"
    report.write_text("under review")
    before = _artifacts(project)
    assert _run(project, "--check").returncode == 0
    assert report.read_text() == "under review"
    assert _artifacts(project) == before
    report.unlink()
    assert _run(project, "--diff").returncode == 0
    assert not report.exists()
    (project / "allowances.json").write_text('{"allow": []}')
    assert _run(project, "--check").returncode == 2
    assert not report.exists()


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
            "[codegen.targets.websocket]", options + "\n[codegen.targets.websocket]"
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
            "[codegen.targets.websocket]",
            f"include-operations = [{json.dumps(operation)}]\n[codegen.targets.websocket]",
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


def test_sdk_preflight_failure_leaves_contracts_and_clients_unwritten(
    project: Path,
) -> None:
    _remove_websocket(project)
    result = _run(project)
    assert result.returncode == 2
    assert (
        "registered or saved contract for openrpc" in json.loads(result.stdout)["error"]
    )
    assert not (project / "contracts").exists()
    assert not (project / "streams").exists()
    assert not (project / "websocket").exists()


def test_sdk_ownership_removes_stale_files_and_preserves_handwritten_files(
    generated_project: Path,
) -> None:
    output = generated_project / "streams"
    manifest = output / ".canon-app-sdk.json"
    value = json.loads(manifest.read_text(encoding="utf-8"))
    value["files"].append("streams/obsolete.py")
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
transports = ["sse"]
language = "python"
output = "."
package = "streams"
[codegen.targets.websocket]
transports = ["websocket"]
language = "python"
output = "."
package = "websocket"
client-name = "ProjectsClient"
""",
        encoding="utf-8",
    )


def _remove_websocket(root: Path) -> None:
    application = root / "application.py"
    source = application.read_text(encoding="utf-8")
    mount = "@router.ws.method(requires=accessible_project)\n"
    assert mount in source
    application.write_text(source.replace(mount, ""), encoding="utf-8")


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
