import json
import subprocess
import sys

import pytest

import fastapi_canon.cli as canon_cli


@pytest.mark.parametrize(
    "code",
    [
        "CAN001",
        "CAN002",
        "CAN003",
        "CAN004",
        "canon.composition.E001",
        "canon.routing.E001",
        "canon.routing.E002",
        "canon.routing.E003",
        "canon.routing.E004",
        "canon.database.E001",
        "canon.mcp.E001",
        "canon.mcp.E002",
        "canon.mcp.E003",
        "canon.mcp.W001",
        "canon.database.W001",
        "canon.handlers.E001",
        "canon.errors.E001",
        "canon.errors.W001",
        "canon.providers.E001",
        "canon.providers.E002",
        "canon.providers.E003",
        "canon.providers.E005",
        "canon.providers.E008",
        "canon.description.E001",
        "canon.contracts.E001",
        "canon.logging.W001",
        "canon.checks.E001",
    ],
)
def test_builtin_codes_have_versioned_meaning_example_repair_and_guide(
    code: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert canon_cli.main(["explain", code, "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["schema_version"] == 1 and report["code"] == code
    assert report["meaning"].strip()
    assert report["example"].strip()
    assert report["repair"].strip()
    assert report["guide"].startswith(
        "https://github.com/mathisarends/fastapi-canon/blob/main/docs/"
    )


@pytest.mark.parametrize("code", ["CAN001", "CAN003", "canon.routing.E002"])
def test_text_explanations_keep_existing_code_names(
    code: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert canon_cli.main(["explain", code]) == 0
    output = capsys.readouterr().out
    assert output.startswith(code + "\n")
    assert "Example:" in output and "Repair:" in output
    assert "Guide: https://github.com/" in output


@pytest.mark.parametrize(
    ("code", "replacement", "guide_anchor"),
    [
        (
            "CANON-029-NATIVE-SSE-ROUTES",
            "response_class=EventSourceResponse",
            "upgrade-to-0290",
        ),
        (
            "CANON-029-WEBSOCKET-CHANNEL-ROUTING",
            "router.include_websocket(",
            "upgrade-to-0290",
        ),
        (
            "CANON-029-WEBSOCKETS-FACADE",
            "Import Inject, WebSocket and WebSocketNamespace from fastapi_canon.",
            "upgrade-to-0290",
        ),
        (
            "CANON-030-SKILL-NAME",
            "uv run fastapi-canon skill install",
            "upgrade-to-0300",
        ),
    ],
)
def test_migration_id_explains_replacement_and_links_upgrade_guide(
    code: str, replacement: str, guide_anchor: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert canon_cli.main(["explain", code, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["schema_version"] == 1
    assert report["code"] == code
    assert replacement in report["repair"]
    assert report["guide"].endswith(f"24-upgrading.md#{guide_anchor}")


@pytest.mark.parametrize("code", ["CAN999", "projects.W001"])
def test_unknown_or_application_codes_return_actionable_json_exit_two(
    code: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert canon_cli.main(["explain", code, "--format", "json"]) == 2
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["schema_version"] == 1 and report["code"] == code
    assert captured.err == ""
    assert code in report["error"]
    assert "fastapi-canon explain --help" in report["error"]
    assert "hint supplied by their check" in report["error"]


@pytest.mark.parametrize("code", ["CAN999", "projects.W001"])
def test_unknown_or_application_codes_return_actionable_text_exit_two(
    code: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert canon_cli.main(["explain", code, "--format", "text"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert code in captured.err
    assert "fastapi-canon explain --help" in captured.err
    assert "hint supplied by their check" in captured.err


def test_explanation_and_help_keep_optional_runtimes_and_apps_unimported() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "\n".join(
                [
                    "import sys",
                    "from fastapi_canon.cli import main",
                    "assert main(['explain', 'CAN003']) == 0",
                    "try:",
                    "    main(['explain', '--help'])",
                    "except SystemExit as error:",
                    "    assert error.code == 0",
                    "assert not any(name in sys.modules for name in ('jinja2', 'jsonschema', 'fastmcp', 'opentelemetry.sdk', 'examples.canonical_errors.app'))",
                ]
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CAN003" in result.stdout and "fastapi-canon explain" in result.stdout
