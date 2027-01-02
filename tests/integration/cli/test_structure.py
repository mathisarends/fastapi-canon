import json
import subprocess
import sys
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
    assert (
        main([*command, "--select", "naming/router-name", "--fail-on", "warning"]) == 1
    )
    assert "app.py:3: naming/router-name [warning]" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        (
            'select = ["architecture", "layout", "naming"]\nignore = ["layout/empty-layer"]',
            {"naming/router-name", "naming/feature-name", "layout/router-location"},
        ),
        (
            'select = ["naming/router-name", "naming/feature-name", "layout/router-location"]',
            {"naming/router-name", "naming/feature-name", "layout/router-location"},
        ),
        (
            'select = ["ALL"]\nignore = ["naming", "layout/router-location"]',
            {"layout/empty-layer"},
        ),
        ('select = ["naming/router-name"]\nignore = ["naming"]', set()),
        ("select = []", set()),
        ('rules = {naming = "error"}', set()),
    ],
)
def test_select_and_ignore_use_the_default_source_root(
    tmp_path: Path,
    settings: str,
    expected: set[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = tmp_path / "fastapi-canon.toml"
    config.write_text(f"[checks.structure]\n{settings}\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("invalid python!", encoding="utf-8")
    package = tmp_path / "src/app/features/jobs"
    (package / "domain").mkdir(parents=True)
    (package / "domain/__init__.py").touch()
    (package / "feature.py").write_text(
        "from fastapi_canon import Feature, Router\n"
        "jobs_router = Router()\njobs = Feature(name='jobs', routers=[jobs_router])\n",
        encoding="utf-8",
    )
    command = ["check", "structure", "--config", str(config), "--format", "json"]
    assert main([*command, "--fail-on", "note"]) == int(bool(expected))
    report = json.loads(capsys.readouterr().out)["applications"][0]["report"]
    assert {item["code"] for item in report["diagnostics"]} == expected


def test_cli_selection_replaces_config_and_adds_ignores(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "fastapi-canon.toml"
    config.write_text(
        '[checks.structure]\nselect = ["architecture"]\nignore = ["naming/feature-name"]',
        encoding="utf-8",
    )
    (tmp_path / "jobs.py").write_text(
        "from fastapi_canon import Router, Feature\n"
        "jobs_router = Router()\njobs = Feature(name='jobs')",
        encoding="utf-8",
    )
    command = ["check", "structure", "--config", str(config), "--fail-on", "warning"]
    assert main(command) == 0
    assert main([*command, "--select", "naming,layout"]) == 1
    output = capsys.readouterr().out
    assert "naming/router-name" in output and "naming/feature-name" not in output
    assert main([*command, "--select", "ALL", "--ignore", "naming/router-name"]) == 0


@pytest.mark.parametrize("flag", ["--select", "--ignore"])
def test_unknown_cli_selectors_are_rejected(
    tmp_path: Path, flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    command = ["check", "structure", str(tmp_path), "--select", "ALL"]
    assert main([*command, flag, "naming/typo"]) == 2
    assert "naming/typo" in capsys.readouterr().err


@pytest.mark.parametrize(
    "result", ["JobResponse | None", "dict[str, Any]", "list[int]"]
)
def test_routing_checks_typed_json_handlers_without_importing_the_app(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], result: str
) -> None:
    config = _config(tmp_path, 'select = ["routing"]')
    (tmp_path / "src/schemas.py").write_text(
        "from pydantic import BaseModel\nclass JobResponse(BaseModel): ...\n",
        encoding="utf-8",
    )
    (tmp_path / "src/routes.py").write_text(
        "from typing import Any\n"
        "from schemas import JobResponse\n"
        "from fastapi_canon import Router\n"
        "raise RuntimeError('imported')\n"
        "router = Router()\n"
        "@router.get('/{job_id}')\n"
        f"async def get(job_id) -> {result}: ...\n"
        "@router.get('/')\n"
        "async def jobs(): ...\n",
        encoding="utf-8",
    )
    command = ["check", "structure", "--config", str(config)]
    assert main(command) == 1
    output = capsys.readouterr().out
    assert "routes.py:7: routing/missing-parameter-annotation [error]" in output
    assert "routes.py:7: routing/pydantic-return-model [error]" in output
    assert "routes.py:9: routing/missing-return-annotation [error]" in output
    assert main([*command, "--select", "routing/pydantic-return-model"]) == 1


@pytest.mark.parametrize(
    ("references", "status"), [('["lib"]', 0), ("[]", 1), ('["missing"]', 2)]
)
def test_reference_roots_resolve_models_without_being_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], references: str, status: int
) -> None:
    config = _config(
        tmp_path, f'select = ["routing", "naming"]\nreference-roots = {references}\n'
    )
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib/shared_models.py").write_text(
        "from fastapi_canon import Router\n"
        "from pydantic import BaseModel\n"
        "class Job(BaseModel): ...\n"
        "job_router = Router()\n"
        "@job_router.get('/')\n"
        "async def read(): ...\n",
        encoding="utf-8",
    )
    (tmp_path / "src/routes.py").write_text(
        "from fastapi_canon import Router\n"
        "from shared_models import Job\n"
        "router = Router()\n"
        "@router.get('/')\n"
        "async def get() -> Job: ...\n",
        encoding="utf-8",
    )
    command = ["check", "structure", "--config", str(config), "--fail-on", "note"]
    assert main(command) == status
    output = capsys.readouterr()
    assert "lib/shared_models.py" not in output.out
    assert ("Checked 1 modules" in output.out) == (status != 2)
    assert ("Cannot resolve shared_models.Job" in output.out) == (status == 1)


@pytest.mark.parametrize(
    ("signature", "status"),
    [
        ("(job_id: int) -> None", 0),
        ("(job_id: int)", 1),
        ("(job_id) -> None", 1),
    ],
)
def test_empty_responses_require_explicit_annotations(
    tmp_path: Path, signature: str, status: int
) -> None:
    config = _config(tmp_path, 'select = ["routing"]')
    (tmp_path / "src/routes.py").write_text(
        "from fastapi_canon import Router\n"
        "router = Router()\n"
        "@router.delete('/{job_id}', status_code=204)\n"
        f"async def delete{signature}: ...\n",
        encoding="utf-8",
    )
    assert main(["check", "structure", "--config", str(config)]) == status


def test_router_location_uses_configured_feature_and_layer(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        """
        select = ["layout/router-location"]
        features = ["backend.modules"]
        [checks.structure.layout]
        presentation = "api"
    """,
    )
    router = tmp_path / "src/backend/modules/jobs/api/router.py"
    router.parent.mkdir(parents=True)
    router.write_text(
        "from fastapi_canon import Router\nrouter = Router()", encoding="utf-8"
    )
    command = ["check", "structure", "--config", str(config), "--fail-on", "note"]
    assert main(command) == 0
    router.rename(router.with_name("routes.py"))
    assert main(command) == 1


def test_public_imports_follow_configured_features_and_layers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _config(
        tmp_path,
        """
        select = ["architecture/cross-feature-import"]
        features = ["backend.modules", "shared.modules"]
        [checks.structure.layout]
        domain = "model"
        infrastructure = "db"
        """,
    )
    package = tmp_path / "src/shared/modules/jobs/model"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "from .entities import Job\nfrom ..db import Store\n__all__ = ['Job', 'Store']",
        encoding="utf-8",
    )
    consumer = tmp_path / "src/backend/modules/alarms/db/provider.py"
    consumer.parent.mkdir(parents=True)
    consumer.write_text("from shared.modules.jobs.model import Job", encoding="utf-8")
    command = ["check", "structure", "--config", str(config)]
    assert main(command) == 0
    consumer.write_text("from shared.modules.jobs.model import Store", encoding="utf-8")
    assert main(command) == 1
    assert "shared.modules.jobs.db.Store" in capsys.readouterr().out


def test_dependency_roles_follow_configured_layers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _config(
        tmp_path,
        """
        select = ["injection/excess-application-services"]
        [checks.structure.layout]
        application = "use_cases"
        presentation = "api"
        """,
    )
    root = tmp_path / "src/app/features/jobs"
    (root / "use_cases").mkdir(parents=True)
    (root / "api").mkdir()
    (root / "use_cases/service.py").write_text(
        "class Validate:\n    def execute(self): ...\n"
        "class Publish:\n    def __call__(self): ...\n",
        encoding="utf-8",
    )
    (root / "api/router.py").write_text(
        "from fastapi_canon import Inject, Router\n"
        "from ..use_cases.service import Validate, Publish\n"
        "router = Router()\n"
        "@router.post('/')\n"
        "def submit(check: Inject[Validate], publish: Inject[Publish]): ...",
        encoding="utf-8",
    )
    cmd = ["check", "structure", "--config", str(config)]
    assert main(cmd) == 0
    assert "injection/excess-application-services [warning]" in capsys.readouterr().out
    assert main([*cmd, "--fail-on", "warning"]) == 1


def test_mapping_namespace_uses_the_configured_presentation_layer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _config(
        tmp_path,
        """
        select = ["errors/mapping-namespace"]
        fail-on = "warning"
        [checks.structure.layout]
        presentation = "api"
        """,
    )
    root = tmp_path / "src/app/features/jobs"
    for layer in ("api", "presentation"):
        package = root / layer / "errors"
        package.mkdir(parents=True)
        (package / "read.py").write_text(
            "from fastapi_canon.error import NotFound\nNOT_FOUND = NotFound(JobMissing)",
            encoding="utf-8",
        )
        (root / layer / "router.py").write_text(
            "from .errors.read import NOT_FOUND", encoding="utf-8"
        )
    command = ["check", "structure", "--config", str(config)]
    assert main(command) == 1
    output = capsys.readouterr().out
    assert "import app.features.jobs.api.errors.read as errors" in output
    assert "presentation/router.py" not in output


@pytest.mark.parametrize("selection", ["composition", "naming/router-name", "layout"])
def test_structure_rejects_each_missing_feature_package(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], selection: str
) -> None:
    config = _config(tmp_path, 'features = ["app.features", "app.featuers"]')
    feature = tmp_path / "src/app/features/jobs/feature.py"
    feature.parent.mkdir(parents=True)
    feature.write_text(
        "from fastapi_canon import Feature\nfeature = Feature(name='jobs')",
        encoding="utf-8",
    )
    command = ["check", "structure", "--config", str(config), "--select", selection]
    assert main([*command, "--require-complete", "--format", "json"]) == 2
    report = json.loads(capsys.readouterr().out)["applications"][0]["report"]
    assert "no feature modules under 'app.featuers'" in report["error"]


def test_overrides_and_configuration_relative_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _config(
        tmp_path,
        """
        select=["ALL"]
        ignore=["naming/feature-name"]
        [checks.structure.rules]
        naming="error"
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
        select=["naming"]
        fail-on="warning"
        [[checks.structure.per-file-ignores]]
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
        ('preset="canonical"', "unknown settings"),
        ('select="ALL"', "structure.select"),
        ('select=["ALL", "unknown"]', "unknown rule"),
        ('ignore=["naming/missing"]', "unknown rule"),
        ('ignore=["layout", "layout"]', "structure.ignore"),
        ('fail-on="off"', "fail-on"),
        ('rules={"naming/unknown"="error"}', "unknown rule"),
        ('rules={naming="yes"}', "expected error"),
        (
            'rules={"layout/empty-layer"={severity="error", name="api"}}',
            "unknown settings",
        ),
        ('rules={"naming/router-name"={severity="error", name="class"}}', "identifier"),
        ('layout={domain="application"}', "distinct"),
        ('features=["bad-name"]', "identifier"),
        ('platform=["bad-name"]', "identifier"),
        ('features=["app.features"]\nplatform=["app.features.shared"]', "overlapping"),
        (
            'per-file-ignores=[{rules=["routing"],paths=["src/**"],reason=" "}]',
            "reason",
        ),
        (
            'per-file-ignores=[{rules=["unknown"],paths=["src/**"],reason="migration"}]',
            "unknown rule",
        ),
        (
            'per-file-ignores=[{rules=["naming"],paths=[],reason="migration"}]',
            "per-file-ignores.paths",
        ),
        ('require-complete="true"', "require-complete must be a boolean"),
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


def test_configured_check_requires_complete_structure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    settings = 'select = ["composition"]\n'
    _config(tmp_path, settings + "require-complete = true")
    app = tmp_path / "src/main.py"
    assert main(["check"]) == 1
    app.write_text(
        "from fastapi_canon import Application\napp = Application(features=[])",
        encoding="utf-8",
    )
    assert main(["check"]) == 0
    app.write_text(
        "from fastapi_canon import Application\napp = Application(features=discover())",
        encoding="utf-8",
    )
    assert main(["check"]) == 1
    _config(tmp_path, settings + "require-complete = false")
    assert main(["check"]) == 0
    assert main(["check", "structure", "--require-complete"]) == 1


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
        select=["naming"]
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


def test_reference_service_passes_all_structure_rules() -> None:
    config = (
        Path(__file__).resolve().parents[3] / "scripts/reference-service/pyproject.toml"
    )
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


def test_structure_hook_skips_unrelated_analyzers(tmp_path: Path) -> None:
    config = _config(tmp_path, 'select = ["ALL"]\n[checks.errors]\nroots = ["src"]')
    (tmp_path / "src/api.py").write_text(
        "from fastapi_canon import Router\nrouter = Router()", encoding="utf-8"
    )
    script = """
import sys
from fastapi_canon.cli import hook
from fastapi_canon.cli.structure import main

status = main(["--config", sys.argv[1]])
for name in ("analysis", "contracts", "components"):
    assert f"fastapi_canon.checks.{name}" not in sys.modules, name
raise SystemExit(status)
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(config)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Checked 1 modules" in result.stdout


def test_platform_slices_follow_configured_packages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _config(
        tmp_path,
        """
        select = ["architecture"]
        features = ["backend.modules"]
        platform = ["backend.shared"]
        """,
    )
    adapter = tmp_path / "src/backend/shared/streams/infrastructure/redis.py"
    adapter.parent.mkdir(parents=True)
    adapter.write_text("class RedisStreams: pass", encoding="utf-8")
    consumer = tmp_path / "src/backend/modules/decks/infrastructure/events.py"
    consumer.parent.mkdir(parents=True)
    statement = "from backend.shared.streams.infrastructure.redis import RedisStreams"
    consumer.write_text(statement, encoding="utf-8")
    command = ["check", "structure", "--config", str(config)]
    assert main(command) == 1
    assert "architecture/cross-feature-import" in capsys.readouterr().out
    adapter.with_name("__init__.py").write_text(
        "from .redis import RedisStreams\n__all__ = ['RedisStreams']", encoding="utf-8"
    )
    consumer.write_text(statement.replace(".redis import", " import"), encoding="utf-8")
    assert main(command) == 0
