from pathlib import Path

import pytest

import fastapi_canon.cli as canon_cli
from fastapi_canon.configuration import config_path

CANON_TABLE = '[tool.fastapi-canon]\napp = "shop.api:app"\n'


def test_dedicated_file_warns_about_ignored_pyproject_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fastapi-canon.toml").write_text("", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(CANON_TABLE, encoding="utf-8")

    assert config_path() == Path("fastapi-canon.toml")
    warning = capsys.readouterr().err
    assert "ignoring [tool.fastapi-canon] in pyproject.toml" in warning


@pytest.mark.parametrize(
    "pyproject",
    [
        pytest.param(None, id="missing"),
        pytest.param("[tool.ruff]\nline-length = 88\n", id="other-tools"),
        pytest.param("[tool", id="invalid"),
    ],
)
def test_dedicated_file_is_silent_without_pyproject_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    pyproject: str | None,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fastapi-canon.toml").write_text("", encoding="utf-8")
    if pyproject is not None:
        (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")

    assert config_path() == Path("fastapi-canon.toml")
    assert capsys.readouterr().err == ""


def test_pyproject_alone_is_used_without_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text(CANON_TABLE, encoding="utf-8")

    assert config_path() == Path("pyproject.toml")
    assert capsys.readouterr().err == ""


def test_failed_generation_still_names_the_ignored_pyproject_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fastapi-canon.toml").write_text(
        '[checks.structure]\nselect = ["naming"]\n', encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        '[tool.fastapi-canon.codegen]\nversion = 2\napp = "shop.api:app"\n',
        encoding="utf-8",
    )

    assert canon_cli.main(["generate"]) == 2
    errors = capsys.readouterr().err
    assert "ignoring [tool.fastapi-canon] in pyproject.toml" in errors
    assert "fastapi-canon generate:" in errors
