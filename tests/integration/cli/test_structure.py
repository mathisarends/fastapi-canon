import json
from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.cli import main


def _config(root: Path, settings: str) -> Path:
    config = root / "fastapi-canon.toml"
    config.write_text(
        '[checks.structure]\nroots = ["src"]\n' + dedent(settings), encoding="utf-8"
    )
    (root / "src").mkdir(exist_ok=True)
    return config


def test_unconfigured_checks_are_off_and_do_not_import_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = "from fastapi_canon import Router\nraise RuntimeError('imported')\njobs=Router()"
    (tmp_path / "app.py").write_text(code, encoding="utf-8")
    command = ["check", "structure", str(tmp_path)]
    assert main(command) == 0
    assert "No structure rules enabled" in capsys.readouterr().out
    assert main([*command, "--select", "naming/router-name"]) == 1
    assert "app.py:3: naming/router-name [error]" in capsys.readouterr().out


def test_overrides_and_configuration_relative_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _config(
        tmp_path,
        """
        preset="canonical"
        [checks.structure.rules]
        naming="error"
        "naming/feature-name"="off"
        "naming/router-name"={severity="warning", name="api"}
        "layout/generic-module"={severity="note",names=["stuff"]}
    """,
    )
    (tmp_path / "src/stuff.py").write_text(
        dedent("""
        from fastapi_canon import Feature,Router
        jobs=Feature(name='jobs')
        router=Router()
    """),
        encoding="utf-8",
    )
    command = ["check", "structure", "--config", str(path)]
    assert main([*command, "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["schema_version"] == 1
    (app,) = result["applications"]
    first, second = app["report"]["diagnostics"]
    assert first["code"] == "layout/generic-module"
    assert first["severity"] == "note"
    assert second["path"] == "src/stuff.py"
    assert second["code"] == "naming/router-name"
    assert second["severity"] == "warning"
    assert "'router' to 'api'" in second["message"]
    assert main([*command, "--fail-on", "warning"]) == 1


def test_ignores_are_scoped_and_stale_entries_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _config(
        tmp_path,
        """
        [checks.structure.rules]
        naming="error"
        [[checks.structure.ignore]]
        rules=["naming/router-name"]
        paths=["src/old/**"]
        reason="Existing imports depend on this name"
    """,
    )
    legacy = tmp_path / "src/old/api.py"
    legacy.parent.mkdir()
    code = "from fastapi_canon import Router\njobs=Router()"
    legacy.write_text(code, encoding="utf-8")
    command = ["check", "structure", "--config", str(path)]
    assert main(command) == 0
    (tmp_path / "src/new.py").write_text(code, encoding="utf-8")
    assert main(command) == 1
    output = capsys.readouterr().out
    assert "src/new.py" in output and "old/api.py" not in output
    legacy.write_text("", encoding="utf-8")
    assert main([*command, "--select", "architecture"]) == 0
    assert main(command) == 1
    assert "Unused structure ignore: Existing imports" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("setting", "error"),
    [
        ('preset="strict"', "unknown preset"),
        ('fail-on="off"', "fail-on"),
        ('rules={"naming/unknown"="off"}', "unknown rule"),
        ('rules={naming="yes"}', "expected error"),
        (
            'rules={"layout/empty-layer"={severity="error", name="api"}}',
            "unknown settings",
        ),
        ('rules={"naming/router-name"={severity="error", name="class"}}', "identifier"),
        ('layout={domain="application"}', "distinct"),
        ('features=["bad-name"]', "identifier"),
        ('ignore=[{rules=["routing"],paths=["src/**"],reason=" "}]', "reason"),
        (
            'ignore=[{rules=["unknown"],paths=["src/**"],reason="migration"}]',
            "unknown rule",
        ),
        ('ignore=[{rules=["naming"],paths=[],reason="migration"}]', "ignore.paths"),
        ("ignored=true", "unknown settings"),
    ],
)
def test_invalid_policy_is_rejected(
    tmp_path: Path, setting: str, error: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _config(tmp_path, setting)
    assert main(["check", "structure", "--config", str(path), "--format", "json"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert error in result["applications"][0]["report"]["error"]


def test_dynamic_registration_is_incomplete_not_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "features/jobs/feature.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "from fastapi_canon import Feature, Router\nrouter=Router()\nfeature=Feature(name='jobs',routers=discover())",
        encoding="utf-8",
    )
    cmd = ["check", "structure", str(tmp_path), "--select", "composition"]
    assert main(cmd) == 0
    output = capsys.readouterr().out
    assert "0 findings, 1 incomplete" in output
    assert main([*cmd, "--require-complete"]) == 1


def test_rules_have_matching_explanations(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["rules", "--format", "json"]) == 0
    rules = json.loads(capsys.readouterr().out)["rules"]
    codes = {item["code"] for item in rules}
    assert {
        "naming/router-name",
        "architecture/layer-import",
        "layout/module-package-conflict",
    } <= codes
    assert len(codes) == len(rules)
    for code in codes:
        assert main(["explain", code, "--format", "json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["code"] == code
        assert data["example"] and data["repair"]


def test_configured_checks_run_together_without_importing_unselected_app(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(
        dedent("""
        [tool.fastapi-canon]
        app="does_not_exist:app"
        [tool.fastapi-canon.checks.structure]
        roots=["."]
        rules={naming="error"}
        [tool.fastapi-canon.checks.errors]
        roots=["."]
    """),
        encoding="utf-8",
    )
    (tmp_path / "api.py").write_text(
        "from fastapi_canon import Router\njobs=Router()\n@jobs.get('/')\ndef get()->int:return 1",
        encoding="utf-8",
    )
    assert main(["check", "--config", str(path)]) == 1
    output = capsys.readouterr().out
    assert "naming/router-name" in output
    assert "Analyzed 1 operations" in output


def test_reference_service_conforms_to_canonical_structure() -> None:
    config = Path(__file__).resolve().parents[3] / "reference-service/pyproject.toml"
    assert (
        main(
            [
                "check",
                "structure",
                "--config",
                str(config),
                "--require-complete",
                "--fail-on",
                "note",
            ]
        )
        == 0
    )
