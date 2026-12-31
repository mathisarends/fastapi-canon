from pathlib import Path
from textwrap import dedent

import pytest

from fastapi_canon.cli import main


def test_create_feature_respects_layout_and_preserves_existing_source(
    tmp_path: Path,
) -> None:
    config = tmp_path / "fastapi-canon.toml"
    config.write_text(
        dedent("""
        [checks.structure]
        roots = ["src"]
        features = ["backend.modules"]
        preset = "canonical"
        [checks.structure.layout]
        presentation = "api"
        [checks.structure.rules]
        "naming/router-name" = { severity="error", name="routes" }
    """),
        encoding="utf-8",
    )
    command = ["new", "feature", "jobs", "--config", str(config)]
    assert main(command) == 0
    package = tmp_path / "src/backend/modules/jobs"
    assert (tmp_path / "src/backend/__init__.py").is_file()
    assert (package.parent / "__init__.py").is_file()
    assert not (tmp_path / "src/__init__.py").exists()
    assert "routes = Router(" in (package / "api/router.py").read_text("utf-8")
    assert "routers=[routes]" in (package / "feature.py").read_text("utf-8")
    assert (
        main(["check", "structure", "--config", str(config), "--fail-on", "note"]) == 0
    )
    source = package / "api/router.py"
    source.write_text("custom", encoding="utf-8")
    assert main(command) == 2
    assert source.read_text("utf-8") == "custom"


def test_scaffold_preserves_existing_namespace_packages(tmp_path: Path) -> None:
    config = tmp_path / "fastapi-canon.toml"
    config.write_text('[checks.structure]\nroots = ["src"]\n', encoding="utf-8")
    app = tmp_path / "src/app"
    app.mkdir(parents=True)
    assert main(["new", "feature", "jobs", "--config", str(config)]) == 0
    assert not (app / "__init__.py").exists()
    assert (app / "features/jobs/feature.py").is_file()


@pytest.mark.parametrize("name", ["../jobs", "a.b", "class", ""])
def test_scaffold_only_accepts_a_package_name(tmp_path: Path, name: str) -> None:
    assert main(["new", "feature", name, "--directory", str(tmp_path)]) == 2
    assert list(tmp_path.iterdir()) == []
