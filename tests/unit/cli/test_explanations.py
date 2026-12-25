import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import fastapi_canon.cli as canon_cli

_ROOT = Path(__file__).resolve().parents[3]
_DOCS_URL = "https://github.com/mathisarends/fastapi-canon/blob/main/docs/"


def _explained_codes() -> list[str]:
    source = (_ROOT / "fastapi_canon/cli/explanations.py").read_text("utf-8")
    return [
        key.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Dict)
        for key in node.keys
        if isinstance(key, ast.Constant)
        and isinstance(key.value, str)
        and re.match(r"CAN|canon\.", key.value)
    ]


def _heading_anchors(guide: Path) -> set[str]:
    prose = re.sub(r"^```.*?^```", "", guide.read_text("utf-8"), flags=re.M | re.S)
    headings = re.findall(r"^#+ (.+)$", prose, flags=re.M)
    return {
        re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
        for heading in headings
    }


def test_every_guide_link_resolves_to_a_heading(
    capsys: pytest.CaptureFixture[str],
) -> None:
    codes = _explained_codes()
    assert {"CAN001", "CANON-030-SKILL-NAME", "canon.checks.E001"} <= set(codes)

    broken = []
    for code in codes:
        assert canon_cli.main(["explain", code, "--format", "json"]) == 0
        link = json.loads(capsys.readouterr().out)["guide"]
        name, _, anchor = link.removeprefix(_DOCS_URL).partition("#")
        guide = _ROOT / "docs" / name
        if not guide.is_file() or (anchor and anchor not in _heading_anchors(guide)):
            broken.append((code, link))

    assert broken == []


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
        "canon.mcp.E004",
        "canon.mcp.W001",
        "canon.database.W001",
        "canon.handlers.E001",
        "canon.errors.E001",
        "canon.errors.W001",
        "canon.providers.E001",
        "canon.providers.E002",
        "canon.providers.E003",
        "canon.providers.E004",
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
            "websocket=WebSocket('/ws')",
            "upgrade-to-0290",
        ),
        (
            "CANON-029-WEBSOCKETS-FACADE",
            "Import Inject and WebSocket from fastapi_canon.",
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
