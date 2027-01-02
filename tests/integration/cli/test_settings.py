import re
from pathlib import Path

import pytest

from fastapi_canon.cli import main
from fastapi_canon.integrations.settings import Settings
from tests.fixtures import settings_built_app
from tests.fixtures.settings_app import ServiceSettings
from tests.fixtures.settings_defaults import (
    AppSettings,
    DecodingDisabledSettings,
    NoDecodeSettings,
    RichSettings,
)

APP = "tests.fixtures.settings_app:application"
WORKER = "tests.fixtures.settings_app:worker"
REFERENCED = "tests.fixtures.settings_references_app:application"
REFERENCED_WORKER = "tests.fixtures.settings_references_app:worker"
DEFAULTS = "tests.fixtures.settings_defaults"
PROCESSES = "tests.fixtures.settings_processes"
BUILT = "tests.fixtures.settings_built_app"
NOT_JSON = "# Default hidden: the variable is not read as JSON\n"
API_TEMPLATE = (
    "# SharedSettings\n# Required | string\nCANON_TEST_REGION=\n"
    "\n# ApiSettings\n# Optional | integer\n# CANON_TEST_API_PAGE_SIZE=20\n"
)
WORKER_ADDITION = (
    "\n# WorkerSettings\n# Optional | integer\n# CANON_TEST_WORKER_BATCH_SIZE=5\n"
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fastapi-canon.toml").write_text(
        f'[settings]\ntargets = ["{PROCESSES}:application", '
        f'"{PROCESSES}:create_worker"]\noutput = ".env.example"\n',
        encoding="utf-8",
    )
    return tmp_path


def test_export_uses_declarations_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CANON_TEST_DB_URL", "private-connection")
    monkeypatch.setenv("CANON_TEST_DB_POOL_SIZE", "invalid-runtime-value")
    assert main(["settings", "export", APP]) == 0
    template = capsys.readouterr().out
    assert template == (
        "# DatabaseSettings\n"
        "# Connection URL\n# Required | secret\nCANON_TEST_DB_URL=\n"
        "# Optional | integer\n# CANON_TEST_DB_POOL_SIZE=10\n"
        "# Optional | boolean\n# CANON_TEST_DB_ECHO=false\n"
        "# Optional | string\n# CANON_TEST_REGION='eu-central-1'\n"
        "# Optional | secret\n# CANON_TEST_DB_TOKEN=\n"
        "# Optional | string\n# CANON_TEST_DB_LABEL=\n"
    )
    path = tmp_path / ".env.example"
    assert main(["settings", "export", WORKER, "--output", str(path)]) == 0
    assert path.read_text(encoding="utf-8") == template
    path.write_text("existing", encoding="utf-8")
    assert main(["settings", "export", APP, "--output", str(path)]) == 2
    assert path.read_text(encoding="utf-8") == "existing"


def test_check_reads_dotenv_and_reports_field_without_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("CANON_TEST_DB_URL=private-url\n", encoding="utf-8")
    assert main(["settings", "check", WORKER]) == 0
    assert capsys.readouterr().out == (
        "Validated 1 settings bindings:\n  DatabaseSettings\n"
    )
    monkeypatch.setenv("CANON_TEST_DB_POOL_SIZE", "private-invalid")
    assert main(["settings", "check", APP]) == 1
    output = capsys.readouterr()
    assert "CANON_TEST_DB_POOL_SIZE: int_parsing" in output.err
    assert "private" not in output.err + output.out


def test_check_lists_every_invalid_settings_class(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CANON_TEST_REGION", raising=False)
    monkeypatch.setenv("CANON_TEST_API_PAGE_SIZE", "private-invalid")
    assert main(["settings", "check", f"{PROCESSES}:application"]) == 1
    assert capsys.readouterr().err == (
        "Invalid settings for SharedSettings\n  CANON_TEST_REGION: missing\n"
        "Invalid settings for ApiSettings\n  CANON_TEST_API_PAGE_SIZE: int_parsing\n"
    )


@pytest.mark.parametrize("action", ["export", "check"])
@pytest.mark.parametrize(
    "target", ["tests.fixtures.settings_app:database", f"{BUILT}:plain"]
)
def test_settings_names_the_repair_for_an_unusable_target(
    action: str, target: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["settings", action, target]) == 2
    error = capsys.readouterr().err
    assert f"{target} is not an Application, a Worker or a FastAPI app" in error
    assert "set targets under [tool.fastapi-canon.settings]" in error


@pytest.mark.parametrize(
    ("built", "declared"),
    [
        pytest.param("app", f"{PROCESSES}:application", id="application"),
        pytest.param("create_app", f"{PROCESSES}:application", id="factory"),
        pytest.param("worker_app", f"{PROCESSES}:create_worker", id="worker"),
        pytest.param("referenced", REFERENCED, id="referenced-settings"),
    ],
)
def test_built_app_exports_the_settings_of_its_application(
    built: str, declared: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["settings", "export", declared]) == 0
    expected = capsys.readouterr().out
    assert main(["settings", "export", f"{BUILT}:{built}"]) == 0
    assert capsys.readouterr().out == expected


def test_configured_app_may_name_a_built_app(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / "fastapi-canon.toml").unlink()
    (project / "pyproject.toml").write_text(
        f'[tool.fastapi-canon]\napp = "{BUILT}:app"\n'
        '[tool.fastapi-canon.settings]\noutput = ".env.example"\n',
        encoding="utf-8",
    )
    assert main(["settings", "export", "--check"]) == 1
    assert capsys.readouterr().out == "Out of date: .env.example\n"
    assert main(["settings", "export"]) == 0
    template = project / ".env.example"
    assert template.read_text(encoding="utf-8") == API_TEMPLATE
    assert main(["settings", "export", "--check"]) == 0


def test_export_finalizes_a_factory_app_once() -> None:
    settings_built_app.shutdowns.clear()
    assert main(["settings", "export", f"{BUILT}:create_app"]) == 0
    assert settings_built_app.shutdowns == ["sdk"]


def test_check_validates_the_settings_of_a_built_app(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CANON_TEST_REGION", "eu")
    assert main(["settings", "check", f"{BUILT}:app"]) == 0
    assert "SharedSettings" in capsys.readouterr().out


def test_template_round_trips_case_sensitive_names_and_aliases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    target = "tests.fixtures.settings_app:create_service"
    assert main(["settings", "export", target]) == 0
    template = capsys.readouterr().out
    assert "PrimaryPort=\n" in template
    assert "LegacyPort" not in template
    assert "# Service title" in template
    assert "# Service_title='Joe\\'s Shop'" in template
    path = tmp_path / ".env"
    path.write_text(
        template.replace("PrimaryPort=", "PrimaryPort=8000").replace(
            "# Service_title=", "Service_title="
        ),
        encoding="utf-8",
    )
    settings = ServiceSettings(_env_file=path)
    assert settings.port == 8000
    assert settings.title == "Joe's Shop"
    monkeypatch.setenv("PrimaryPort", "invalid-number")
    assert main(["settings", "check", target]) == 1
    assert "PrimaryPort: int_parsing" in capsys.readouterr().err


@pytest.mark.parametrize("target", [REFERENCED, REFERENCED_WORKER])
def test_export_needs_no_values_for_settings_that_integrations_reference(
    target: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CANON_TEST_APP_LOG_LEVEL", raising=False)
    monkeypatch.delenv("CANON_TEST_APP_DATABASE_URL", raising=False)
    assert main(["settings", "export", target]) == 0
    assert capsys.readouterr().out == (
        "# AppSettings\n"
        "# Required | DEBUG, INFO, WARNING\nCANON_TEST_APP_LOG_LEVEL=\n"
        "# Required | secret\nCANON_TEST_APP_DATABASE_URL=\n"
        "# Optional | boolean\n# CANON_TEST_APP_ECHO=false\n"
    )


@pytest.mark.parametrize(
    ("url", "status", "message"),
    [
        pytest.param("sqlite://", 0, "Validated 1", id="valid"),
        pytest.param(
            None, 1, "CANON_TEST_APP_DATABASE_URL: missing", id="missing-value"
        ),
        pytest.param(
            "mysql://user:private-password@host/app",
            1,
            "Database url from AppSettings.database_url: Database supports",
            id="unsupported-database",
        ),
        pytest.param(
            "postgresql://user:p@ss:private-password@host/app",
            1,
            "Database url from AppSettings.database_url has an invalid value",
            id="malformed-url",
        ),
    ],
)
def test_check_validates_settings_that_integrations_reference(
    url: str | None,
    status: int,
    message: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CANON_TEST_APP_LOG_LEVEL", "DEBUG")
    monkeypatch.delenv("CANON_TEST_APP_DATABASE_URL", raising=False)
    if url is not None:
        monkeypatch.setenv("CANON_TEST_APP_DATABASE_URL", url)
    assert main(["settings", "check", REFERENCED]) == status
    output = capsys.readouterr()
    assert message in output.err + output.out
    assert "private" not in output.err + output.out


def test_serve_reports_invalid_referenced_settings_as_failed_startup(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CANON_TEST_APP_LOG_LEVEL", raising=False)
    monkeypatch.setenv("CANON_TEST_APP_DATABASE_URL", "sqlite://")
    with pytest.raises(SystemExit) as stopped:
        main(["serve", "--app", REFERENCED, "--port", "0"])
    assert stopped.value.code == 3
    assert "CANON_TEST_APP_LOG_LEVEL: missing" in capsys.readouterr().err


def test_export_shows_choices_kinds_and_defaults(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["settings", "export", f"{DEFAULTS}:simple"]) == 0
    assert capsys.readouterr().out == (
        "# AppSettings\n"
        "# Optional | lax, strict\n# MODE='lax'\n"
        "# Optional | string\n# REGION='eu'\n"
        "# Optional | path\n# DATA_DIR='data'\n"
        "# Optional | url\n# API_URL='https://example.com/'\n"
        "# Optional | number\n# TIMEOUT=10\n"
        "# Optional | string\n# REDIS_URL='redis://localhost:6379/0'\n"
    )


def test_export_writes_rich_defaults_as_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["settings", "export", f"{DEFAULTS}:rich"]) == 0
    template = capsys.readouterr().out
    assert "# Optional | low, 'very high'\n# LEVEL='very high'\n" in template
    assert "# Optional | integer, auto\n# RETRIES='auto'\n" in template
    assert "LOGS='var/log'\n" in template
    assert """ORIGINS='["a", "b"]'\n""" in template
    assert """SERVER='{"hostName": "localhost"}'\n""" in template
    assert "private-token" not in template


@pytest.mark.parametrize(
    ("target", "model", "without_value"),
    [
        pytest.param("simple", AppSettings, set(), id="simple"),
        pytest.param("rich", RichSettings, set(), id="rich"),
        pytest.param(
            "no_decode",
            NoDecodeSettings,
            {"worker_urls", "hosts", "window"},
            id="no-decode",
        ),
        pytest.param(
            "decoding_disabled",
            DecodingDisabledSettings,
            {"required", "worker_urls", "server"},
            id="decoding-disabled",
        ),
    ],
)
def test_each_uncommented_default_loads_as_the_same_value(
    target: str,
    model: type[Settings],
    without_value: set[str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["settings", "export", f"{DEFAULTS}:{target}"]) == 0
    template = capsys.readouterr().out
    lines = re.findall(r"(?m)^# ([A-Z_]+)=(.+)$", template)
    exported = {name.lower() for name, _ in lines}
    assert exported == set(model.model_fields) - without_value
    required = {name: () for name, f in model.model_fields.items() if f.is_required()}
    defaults = model(**required)
    path = tmp_path / ".env"
    path.write_text(template, encoding="utf-8", newline="\n")
    assert model(_env_file=path, **required).model_fields_set == set(required)
    for name, value in lines:
        path.write_text(f"{name}={value}\n", encoding="utf-8", newline="\n")
        settings = model(_env_file=path, **required)
        assert settings.model_fields_set == {name.lower(), *required}
        assert settings == defaults


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        pytest.param(
            "no_decode",
            "# NoDecodeSettings\n"
            f"# Optional | value\n{NOT_JSON}# WORKER_URLS=\n"
            f"# Optional | value\n{NOT_JSON}# HOSTS=\n"
            f"# Optional | value\n{NOT_JSON}# WINDOW=\n"
            "# Optional | value, string\n# MIXED='a'\n"
            "# Optional | string\n# REGION='eu'\n"
            "# Optional | json\n# LIMITS='[1, 2]'\n"
            """# Optional | json\n# OPTIONAL='["a", "b"]'\n""",
            id="no-decode",
        ),
        pytest.param(
            "decoding_disabled",
            "# DecodingDisabledSettings\n"
            "# Required | value\nREQUIRED=\n"
            f"# Optional | value\n{NOT_JSON}# WORKER_URLS=\n"
            f"# Optional | value\n{NOT_JSON}# SERVER=\n"
            "# Optional | string\n# REGION='eu'\n"
            "# Optional | number\n# TIMEOUT=10\n"
            "# Optional | json\n# PORTS='[80, 443]'\n"
            "# Optional | json\n# LIMITS='[1, 2]'\n"
            """# Optional | value\n# PAYLOAD='{"a": 1}'\n""",
            id="decoding-disabled",
        ),
    ],
)
def test_export_writes_json_only_for_fields_that_read_it(
    target: str, expected: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["settings", "export", f"{DEFAULTS}:{target}"]) == 0
    assert capsys.readouterr().out == expected


def test_export_hides_private_and_unwritable_defaults(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["settings", "export", f"{DEFAULTS}:hidden"]) == 0
    password = "# Default hidden: contains a password, use SecretStr\n"
    assert capsys.readouterr().out == (
        "# HiddenSettings\n"
        f"# Optional | url\n{password}# DATABASE=\n"
        f"# Optional | json\n{password}# REPLICAS=\n"
        f"# Optional | string\n{password}# LEGACY=\n"
        "# Optional | string\n# SALT=\n"
        "# Optional | string\n"
        '# Default, which dotenv would expand: "${HOME}/data"\n# TEMPLATE=\n'
        "# Optional | json\n# SERVER=\n"
        "# Optional | secret\n# TOKEN=\n"
        "# Optional | path\n# INTERNAL=\n"
        "# Optional | path\n# GENERATED=\n"
        "# Optional | integer\n# MISSING=\n"
    )


def test_configured_export_refreshes_one_template_for_every_process(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    template = project / ".env.example"
    assert main(["settings", "export"]) == 0
    assert template.read_text(encoding="utf-8") == API_TEMPLATE + WORKER_ADDITION
    template.write_text("outdated\n", encoding="utf-8")
    assert main(["settings", "export"]) == 0
    assert template.read_text(encoding="utf-8") == API_TEMPLATE + WORKER_ADDITION
    assert main(["settings", "export", "--check", "--diff"]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "outdated",
    [
        pytest.param(API_TEMPLATE, id="setting-added"),
        pytest.param(API_TEMPLATE + WORKER_ADDITION + "OLD=\n", id="setting-removed"),
        pytest.param(
            API_TEMPLATE + WORKER_ADDITION.replace("5", "6"), id="default-changed"
        ),
        pytest.param(None, id="missing-file"),
    ],
)
def test_configured_check_reports_drift_without_writing(
    outdated: str | None, project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    template = project / ".env.example"
    if outdated is not None:
        template.write_text(outdated, encoding="utf-8")
    assert main(["settings", "export", "--check"]) == 1
    assert capsys.readouterr().out == "Out of date: .env.example\n"
    assert main(["settings", "export", "--diff"]) == 1
    assert "+++ .env.example" in capsys.readouterr().out
    current = template.read_text(encoding="utf-8") if template.exists() else None
    assert current == outdated


def test_configured_targets_default_to_the_app_and_workers(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = project / "pyproject.toml"
    (project / "fastapi-canon.toml").unlink()
    config.write_text(
        f'[tool.fastapi-canon]\napp = "{PROCESSES}:application"\n'
        f'workers = ["{PROCESSES}:create_worker"]\n'
        '[tool.fastapi-canon.settings]\noutput = "deploy/.env.example"\n',
        encoding="utf-8",
    )
    elsewhere = project / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert main(["settings", "export", "--config", str(config)]) == 0
    template = project / "deploy" / ".env.example"
    assert template.read_text(encoding="utf-8") == API_TEMPLATE + WORKER_ADDITION


def test_explicit_targets_and_output_leave_existing_files_alone(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    targets = [f"{PROCESSES}:application", f"{PROCESSES}:create_worker"]
    assert main(["settings", "export", *targets]) == 0
    assert capsys.readouterr().out == API_TEMPLATE + WORKER_ADDITION
    assert not (project / ".env.example").exists()
    template = project / "copy.env"
    assert main(["settings", "export", "--output", str(template)]) == 0
    template.write_text("existing", encoding="utf-8")
    assert main(["settings", "export", "--output", str(template)]) == 2
    assert "already exists" in capsys.readouterr().err
    assert main(["settings", "export", "--output", str(template), "--check"]) == 1
    assert template.read_text(encoding="utf-8") == "existing"


def test_export_rejects_processes_that_declare_a_variable_differently(
    capsys: pytest.CaptureFixture[str],
) -> None:
    targets = [f"{PROCESSES}:application", f"{PROCESSES}:conflicting_worker"]
    assert main(["settings", "export", *targets]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert (
        "SharedSettings and OtherRegionSettings declare CANON_TEST_REGION differently"
        in output.err
    )


@pytest.mark.parametrize(
    ("config", "arguments", "message"),
    [
        pytest.param(None, [], "Pass a target or --config", id="no-config"),
        pytest.param("", [], "set app, workers or [settings] targets", id="no-target"),
        pytest.param(
            f'app = "{APP}"', ["--check"], "need --output", id="check-without-output"
        ),
        pytest.param(
            '[settings]\ntargets = "app:app"', [], "settings.targets", id="targets-type"
        ),
        pytest.param(
            f'app = "{APP}"\n[settings]\noutput = ".env"',
            [],
            "must not be .env",
            id="private-dotenv",
        ),
        pytest.param(
            f'app = "{APP}"\n[settings]\noutput = 1',
            [],
            "settings.output",
            id="output-type",
        ),
        pytest.param(
            f'app = "{APP}"\n[settings]\nfile = "x"',
            [],
            "unknown settings in settings: file",
            id="unknown-key",
        ),
    ],
)
def test_export_explains_unusable_configuration(
    config: str | None,
    arguments: list[str],
    message: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("SECRET=value\n", encoding="utf-8")
    if config is not None:
        (tmp_path / "fastapi-canon.toml").write_text(config, encoding="utf-8")
    assert main(["settings", "export", *arguments]) == 2
    assert message in capsys.readouterr().err
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "SECRET=value\n"
