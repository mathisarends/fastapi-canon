import json
from dataclasses import replace
from pathlib import Path

import pytest

from fastapi_canon import __version__
from fastapi_canon.codegen import GeneratedOutputError
from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from fastapi_canon.errors import ConfigurationError


@pytest.mark.parametrize("language", ["python", "typescript"])
@pytest.mark.parametrize(
    ("transport", "previous"),
    [
        ("sse", ".fastapi-canon-sse.json"),
        ("sse", ".fastapi-streams.json"),
        ("websocket", ".canon-websockets-sdk.json"),
        ("websocket", ".rpcgen/manifest.json"),
    ],
)
def test_adopt_a_transport_package_without_claiming_handwritten_files(
    tmp_path: Path,
    language: str,
    transport: str,
    previous: str,
) -> None:
    config = load_config(_project(tmp_path, language, transport))
    root = (
        tmp_path / "clients/project/api" if language == "python" else tmp_path / "web"
    )
    root.mkdir(parents=True)
    stale = root / "internal/obsolete"
    stale.parent.mkdir()
    stale.write_text("stale")
    keep = root / "custom.txt"
    keep.write_text("handwritten")
    shared = root / ("__init__.py" if language == "python" else "package.json")
    shared.write_text("old")
    old = root / previous
    old.parent.mkdir(exist_ok=True)
    old.write_text(json.dumps({"files": ["internal/obsolete", shared.name]}))
    baseline = replace(config.targets[0], output=tmp_path / "baseline")
    generate(replace(config, targets=(baseline,)))
    _, result = generate(config, check=True, diff=True)
    assert result.status == "drift" and previous in result.diff.replace("\\", "/")
    assert old.exists() and stale.exists() and shared.read_text() == "old"
    generate(config, targets=("api",))
    assert not old.exists() and not stale.parent.exists()
    assert keep.read_text() == "handwritten" and shared.read_text() != "old"
    manifest = json.loads((root / ".canon-app-sdk.json").read_bytes())
    assert manifest["generation"]["generator_version"] == __version__
    assert manifest["generation"]["target"] == language
    assert len(manifest["generation"]["schema_sha256"]) == 64
    assert not any(name.endswith("custom.txt") for name in manifest["files"])
    assert generate(config, offline=True, check=True)[1].status == "current"


@pytest.mark.parametrize("relative", ["../sibling.py", "/root.py", "C:/file.py"])
def test_a_previous_transport_manifest_cannot_write_outside_its_package(
    tmp_path: Path, relative: str
) -> None:
    config = load_config(_project(tmp_path, "python", "websocket"))
    root = tmp_path / "clients/project/api"
    root.mkdir(parents=True)
    old = root / ".canon-websockets-sdk.json"
    old.write_text(json.dumps({"files": [relative]}))
    with pytest.raises(
        GeneratedOutputError, match=r"Unsafe generated path|escapes output"
    ):
        generate(config)
    assert list(root.iterdir()) == [old]
    assert not (tmp_path / "contracts").exists()


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_diagnostics_and_manifest_identify_the_same_contract(
    tmp_path: Path, language: str
) -> None:
    root = (
        tmp_path / "clients/project/api" if language == "python" else tmp_path / "web"
    )
    config = load_config(
        _project(
            tmp_path,
            language,
            "sse",
            'strict = true\ndiagnostics = "reviews/diagnostics.json"',
        )
    )
    generate(config)
    report = json.loads((tmp_path / "reviews/diagnostics.json").read_bytes())
    manifest = json.loads((root / ".canon-app-sdk.json").read_bytes())
    assert report["generation"] == manifest["generation"]
    assert report["diagnostics"] == []
    assert generate(config, offline=True, check=True)[1].status == "current"


def test_adoption_stops_before_touching_an_unowned_client_file(tmp_path: Path) -> None:
    config = load_config(_project(tmp_path, "python", "sse"))
    root = tmp_path / "clients/project/api"
    root.mkdir(parents=True)
    old = root / ".fastapi-canon-sse.json"
    old.write_text(json.dumps({"files": ["client.py"]}))
    (root / "client.py").write_text("previous")
    (root / "context.py").write_text("handwritten")
    with pytest.raises(GeneratedOutputError, match="not owned"):
        generate(config)
    assert old.exists()
    assert (root / "client.py").read_text() == "previous"
    assert (root / "context.py").read_text() == "handwritten"
    assert not (tmp_path / "contracts").exists()


def test_reject_diagnostic_options_without_sse(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="strict needs the sse transport"):
        load_config(_project(tmp_path, "python", "http", "strict = true"))


def test_sibling_packages_share_an_output_root_but_may_not_overlap(
    tmp_path: Path,
) -> None:
    path = _project(tmp_path, "python", "sse")
    source = path.read_text().replace('output = "clients"', 'output = "."')
    source += (
        '\n[codegen.targets.chat]\nlanguage = "python"\noutput = "."\n'
        'package = "project.chat"\ntransports = ["websocket"]\n'
    )
    path.write_text(source)
    generate(load_config(path))
    for package in ("api", "chat"):
        assert (tmp_path / "project" / package / ".canon-app-sdk.json").is_file()
    path.write_text(source.replace("project.chat", "project.api.chat"))
    with pytest.raises(ConfigurationError, match="must not overlap"):
        load_config(path)


def _project(root: Path, language: str, transport: str, extra: str = "") -> Path:
    config = root / "fastapi-canon.toml"
    output = (
        'output = "clients"\npackage = "project.api"'
        if language == "python"
        else 'output = "web"'
    )
    config.write_text(
        '[codegen]\nversion = 2\napp = "examples.canonical_errors.app:create_app"\n'
        f'[codegen.targets.api]\nlanguage = "{language}"\n{output}\n'
        f'transports = ["{transport}"]\n{extra}\n',
        encoding="utf-8",
    )
    return config
