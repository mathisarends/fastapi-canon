import re
from pathlib import Path

import pytest

from fastapi_canon.cli import main
from tests.fixtures.settings_app import ServiceSettings
from tests.fixtures.settings_defaults import RichSettings

APP = "tests.fixtures.settings_app:application"
WORKER = "tests.fixtures.settings_app:worker"
REFERENCED = "tests.fixtures.settings_references_app:application"
REFERENCED_WORKER = "tests.fixtures.settings_references_app:worker"
DEFAULTS = "tests.fixtures.settings_defaults"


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


def test_settings_rejects_non_composition_target(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["settings", "export", "tests.fixtures.settings_app:database"]) == 2
    assert "Application or Worker" in capsys.readouterr().err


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


def test_exported_defaults_load_as_the_same_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["settings", "export", f"{DEFAULTS}:rich"]) == 0
    template = capsys.readouterr().out
    assert "# Optional | low, 'very high'\n# LEVEL='very high'\n" in template
    assert "# Optional | integer, auto\n# RETRIES='auto'\n" in template
    assert "LOGS='var/log'\n" in template
    assert """ORIGINS='["a", "b"]'\n""" in template
    assert """SERVER='{"hostName": "localhost"}'\n""" in template
    assert "private-token" not in template
    path = tmp_path / ".env"
    path.write_text(template, encoding="utf-8", newline="\n")
    assert not RichSettings(_env_file=path).model_fields_set
    active = re.sub(r"(?m)^# (?=[A-Z]+=)", "", template)
    path.write_text(active, encoding="utf-8", newline="\n")
    settings = RichSettings(_env_file=path)
    assert settings.model_fields_set == set(RichSettings.model_fields)
    assert settings == RichSettings()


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
