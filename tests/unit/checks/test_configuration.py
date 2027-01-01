from pathlib import Path

import pytest

from fastapi_canon.checks.configuration import GatePolicy, load_applications
from fastapi_canon.errors import ConfigurationError


def _policy(
    tmp_path: Path, settings: str, *, project: str = "", app: str | None = None
) -> GatePolicy | None:
    path = tmp_path / "fastapi-canon.toml"
    path.write_text(
        f'app = "main:app"\n{project}\n[checks.composition]\n{settings}\n',
        encoding="utf-8",
    )
    [application] = load_applications([path], app=app)
    assert application.composition is not None
    return application.composition.gates


def test_reads_the_public_operations(tmp_path: Path) -> None:
    settings = (
        "require-gates = true\n"
        'public-operations = ["health.get"]\n'
        'public-mcp-operations = ["catalog_search"]'
    )

    assert _policy(tmp_path, settings) == GatePolicy(
        public_operations=("health.get",), public_mcp_operations=("catalog_search",)
    )
    assert _policy(tmp_path, "require-gates = false") is None


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ('require-gates = "yes"', "require-gates must be a boolean"),
        (
            'require-gates = true\npublic-operations = "health.get"',
            "checks.composition.public-operations must be unique nonempty strings",
        ),
        (
            'require-gates = true\npublic-mcp-operations = ["search", "search"]',
            "checks.composition.public-mcp-operations must be unique nonempty strings",
        ),
        (
            'public-operations = ["health.get"]',
            "checks.composition.public-operations needs require-gates = true",
        ),
        (
            "require-gates = false\npublic-mcp-operations = []",
            "checks.composition.public-mcp-operations needs require-gates = true",
        ),
    ],
)
def test_rejects_invalid_gate_settings(
    tmp_path: Path, settings: str, message: str
) -> None:
    with pytest.raises(ConfigurationError, match=message):
        _policy(tmp_path, settings)


@pytest.mark.parametrize(
    ("project", "checked"),
    [
        pytest.param("", True, id="only-target"),
        pytest.param('workers = ["jobs:worker"]', False, id="without-the-workers"),
    ],
)
def test_app_option_keeps_the_gates_only_for_every_target(
    tmp_path: Path, project: str, checked: bool
) -> None:
    policy = _policy(tmp_path, "require-gates = true", project=project, app="main:app")

    assert (policy is not None) is checked
