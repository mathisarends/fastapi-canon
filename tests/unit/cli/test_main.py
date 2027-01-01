import subprocess
import sys
from pathlib import Path

import pytest

import fastapi_canon.cli as canon_cli


@pytest.mark.parametrize("command", ["contracts", "generate", "skill", "explain"])
def test_subcommand_help_uses_the_fastapi_canon_command(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        canon_cli.main([command, "--help"])
    assert exit_info.value.code == 0
    assert f"fastapi-canon {command}" in capsys.readouterr().out


@pytest.mark.parametrize("kind", ["errors", "composition"])
def test_check_help_describes_the_selected_subcommand(
    kind: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        canon_cli.main(["check", kind, "--help"])
    assert exit_info.value.code == 0
    output = capsys.readouterr().out
    assert f"usage: fastapi-canon check {kind}" in output
    assert "--fail-on" in output and "--require-complete" in output


def test_check_errors_missing_roots_uses_the_public_command_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        canon_cli.main(["check", "errors"])
    assert exit_info.value.code == 2
    assert "fastapi-canon check errors" in capsys.readouterr().err


def test_check_help_lists_its_subcommands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        canon_cli.main(["check", "--help"])
    assert exit_info.value.code == 0
    output = capsys.readouterr().out
    assert "errors" in output and "composition" in output


def test_static_check_runs_structure_and_errors_without_importing_the_application(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "fastapi-canon.toml"
    config.write_text(
        '[checks.structure]\nselect = ["naming"]\n'
        '[checks.errors]\nroots = ["."]\n'
        '[checks.composition]\napp = "api:app"\n',
        encoding="utf-8",
    )
    (tmp_path / "api.py").write_text("raise RuntimeError()", encoding="utf-8")
    assert canon_cli.main(["check", "--static", "--config", str(config)]) == 0
    output = capsys.readouterr().out
    assert "Checked 1 modules" in output and "Analyzed 0 operations" in output


def test_static_check_needs_a_static_section(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "fastapi-canon.toml"
    config.write_text('[checks.composition]\napp = "api:app"\n', encoding="utf-8")
    assert canon_cli.main(["check", "--static", "--config", str(config)]) == 2
    assert "configure [checks.structure] or [checks.errors]" in capsys.readouterr().err


def test_check_covers_every_configuration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = ["check"]
    for name, select in (("first", "naming"), ("second", "unknown")):
        config = tmp_path / name / "fastapi-canon.toml"
        config.parent.mkdir()
        config.write_text(f'[checks.structure]\nselect = ["{select}"]\n', "utf-8")
        arguments += ["--config", str(config)]
    assert canon_cli.main(arguments) == 2
    output = capsys.readouterr()
    assert "Checked 0 modules" in output.out and "unknown" in output.err


def test_module_entry_point_checks_errors_without_importing_application(
    tmp_path: Path,
) -> None:
    (tmp_path / "api.py").write_text(
        "from fastapi_canon import Router\n"
        "raise RuntimeError('must not import')\n"
        "router = Router()\n"
        "@router.get('/')\n"
        "def endpoint() -> str: return 'ok'\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-I", "-m", "fastapi_canon", "check", "errors", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "Analyzed 1 operations" in result.stdout


def test_skill_install_restores_previous_tree_when_replacement_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    destination = tmp_path / "skill"
    destination.mkdir()
    existing = destination / "SKILL.md"
    previous = "---\nname: fastapi-canon\n---\nPrevious skill"
    existing.write_text(previous, encoding="utf-8")
    rename = Path.rename

    def fail_install(path: Path, target: str | Path) -> Path:
        if path.name == "skill" and Path(target) == destination:
            raise PermissionError("Destination is busy")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_install)

    result = canon_cli.main(
        ["skill", "install", "--destination", str(destination), "--force"]
    )

    assert result == 2
    assert "Destination is busy" in capsys.readouterr().err
    assert existing.read_text("utf-8") == previous
    assert list(destination.iterdir()) == [existing]
    assert list(tmp_path.iterdir()) == [destination]


def test_generate_help_explains_selection_json_and_exit_policy(
    capsys: pytest.CaptureFixture[str],
) -> None:
    text = _help_text(["generate", "--help"], capsys)
    assert "repeat for several targets" in text
    assert "default: all targets" in text
    assert "text (default)" in text and "versioned json" in text
    assert "implies --check" in text
    assert "without importing application code" in text
    assert "--app overrides the project app, which overrides codegen.app" in text
    assert "without an app, saved contracts are read" in text
    assert "live sources import application code" in text
    assert "lifespan is never entered" in text
    assert "1 drift" in text and "2 invalid configuration" in text


def test_composition_help_explains_target_defaults_threshold_and_completeness(
    capsys: pytest.CaptureFixture[str],
) -> None:
    text = _help_text(["check", "composition", "--help"], capsys)
    assert "one application, worker or fastapi app" in text
    assert "synchronous factory called without arguments" in text
    assert "dotted attributes" in text
    assert "and the project workers" in text
    assert "checks.composition.app, then the project app, then codegen.app" in text
    assert "--app overrides a single config" in text
    assert "error (default)" in text and "include warnings" in text
    assert "exit 1 if a check is skipped or incomplete" in text
    assert "not proof of runtime exception coverage" in text
    assert "lifespan is never entered" in text


def test_inspect_help_explains_automatic_factory_and_snapshot_scope(
    capsys: pytest.CaptureFixture[str],
) -> None:
    text = _help_text(["inspect", "--help"], capsys)
    assert "installed composition" in text
    assert "read the project app or fall back to codegen.app" in text
    assert "module:app or module:factory" in text
    assert "json snapshot/check report" in text
    assert "imports and synchronous app factories execute application code" in text
    assert "lifespan is never entered" in text
    assert "2 invalid target" in text


def test_error_check_help_distinguishes_independent_source_policies(
    capsys: pytest.CaptureFixture[str],
) -> None:
    text = _help_text(["check", "errors", "--help"], capsys)
    assert "without importing application code" in text
    assert "can001/can002 missing mappings or declarations" in text
    assert "can003 incomplete analysis or roots with neither supported" in text
    assert "operations nor a worker" in text
    assert "independent of --fail-on" in text
    assert "not proof of all runtime exception paths" in text
    assert "2 invalid roots, configuration, source or arguments" in text


def test_source_read_failure_uses_the_installed_command_name(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        canon_cli.main(["check", "errors", str(tmp_path)])
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert message.startswith("fastapi-canon check errors:")
    assert "broken.py" in message


def _help_text(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as error:
        canon_cli.main(arguments)
    assert error.value.code == 0
    return " ".join(capsys.readouterr().out.lower().split())
