import json
import subprocess
import sys
from functools import partial
from pathlib import Path

import pytest

from fastapi_canon.codegen import write_generated_files

MANIFEST = ".canon-app-sdk.json"
_write = partial(
    write_generated_files,
    manifest=MANIFEST,
    package_manifests=(".fastapi-streams.json",),
)


def _manifest(*files: str) -> str:
    return json.dumps({"files": [*files, MANIFEST]}, indent=2) + "\n"


def test_a_new_run_removes_only_previously_generated_files(tmp_path: Path) -> None:
    output = tmp_path / "client"
    _write(
        output,
        {
            "api/current.py": "current\n",
            "api/stale.py": "stale\n",
            MANIFEST: _manifest("api/current.py", "api/stale.py"),
        },
    )
    custom = output / "api" / "custom.py"
    custom.write_text("custom\n", encoding="utf-8")

    changed = _write(
        output,
        {
            "api/current.py": "current\n",
            MANIFEST: _manifest("api/current.py"),
        },
    )

    assert changed == (output / MANIFEST, output / "api" / "stale.py")
    assert not (output / "api" / "stale.py").exists()
    assert custom.read_text(encoding="utf-8") == "custom\n"
    assert not _write(
        output,
        {"api/current.py": "current\n", MANIFEST: _manifest("api/current.py")},
        check=True,
    )


def test_check_reports_stale_files_without_changing_anything(tmp_path: Path) -> None:
    output = tmp_path / "client"
    old_manifest = _manifest("stale.py")
    _write(
        output,
        {"stale.py": "stale\n", MANIFEST: old_manifest},
    )

    changed = _write(
        output,
        {MANIFEST: _manifest()},
        check=True,
    )

    assert changed == (output / MANIFEST, output / "stale.py")
    assert (output / "stale.py").read_text(encoding="utf-8") == "stale\n"
    assert (output / MANIFEST).read_text(encoding="utf-8") == old_manifest


def test_an_unsafe_manifest_path_is_rejected_before_writing(tmp_path: Path) -> None:
    output = tmp_path / "client"
    _write(output, {MANIFEST: _manifest("../outside.py")})

    with pytest.raises(ValueError, match="Unsafe generated path"):
        _write(output, {"new.py": "new\n", MANIFEST: _manifest("new.py")})

    assert not (output / "new.py").exists()


@pytest.mark.parametrize("check", [False, True])
@pytest.mark.parametrize("manifest", ["{", "[]", '{"files": [1]}', "{}"])
def test_corrupt_manifest_fails_before_modifying_output(
    tmp_path: Path,
    check: bool,
    manifest: str,
) -> None:
    ownership = tmp_path / MANIFEST
    ownership.write_text(manifest, encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid generated manifest"):
        _write(tmp_path, {"new.py": "new"}, check=check)
    assert ownership.read_text(encoding="utf-8") == manifest
    assert not (tmp_path / "new.py").exists()


@pytest.mark.parametrize(
    "unsafe",
    [
        "/absolute.ts",
        "C:/drive.ts",
        "../outside.py",
        "a\\outside.py",
        "C:outside.py",
        "",
        ".",
    ],
)
def test_new_paths_are_preflighted_before_any_write(
    tmp_path: Path, unsafe: str
) -> None:
    with pytest.raises(ValueError, match=r"generated path|Generated path"):
        _write(tmp_path, {"safe.py": "safe", unsafe: "unsafe"})
    assert not tuple(tmp_path.iterdir())


def test_failed_atomic_replace_preserves_old_file_and_cleans_temporary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "client.py"
    target.write_text("old", encoding="utf-8")

    def fail_replace(source: Path, destination: Path) -> Path:
        raise OSError("replace failed")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        _write(tmp_path, {"client.py": "new"}, protect_unowned=False)
    assert target.read_text(encoding="utf-8") == "old"
    assert tuple(tmp_path.iterdir()) == (target,)


@pytest.mark.parametrize("canonical_exists", [False, True])
def test_writer_migrates_legacy_manifest_and_preserves_unowned_files(
    tmp_path: Path, canonical_exists: bool
) -> None:
    legacy = tmp_path / ".fastapi-streams.json"
    legacy.write_text(json.dumps({"files": ["stale.ts"]}), encoding="utf-8")
    (tmp_path / "stale.ts").write_text("old", encoding="utf-8")
    handwritten = tmp_path / "handwritten.ts"
    handwritten.write_text("keep", encoding="utf-8")
    if canonical_exists:
        (tmp_path / MANIFEST).write_text(
            json.dumps({"files": ["other.ts"]}), encoding="utf-8"
        )
        (tmp_path / "other.ts").write_text("old", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    changed = _write(
        tmp_path, {"new.ts": "new", MANIFEST: _manifest("new.ts")}, check=True
    )
    assert legacy in changed and tmp_path / "stale.ts" in changed
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before

    _write(tmp_path, {"new.ts": "new", MANIFEST: _manifest("new.ts")})
    assert {path.name for path in tmp_path.iterdir()} == {
        MANIFEST,
        "new.ts",
        "handwritten.ts",
    }
    assert handwritten.read_text("utf-8") == "keep"
    assert not _write(
        tmp_path, {"new.ts": "new", MANIFEST: _manifest("new.ts")}, check=True
    )


def test_writer_preflights_unsafe_legacy_manifest_before_migration(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / ".fastapi-streams.json"
    content = json.dumps({"files": ["../outside.ts"]})
    legacy.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="Unsafe"):
        _write(tmp_path, {"safe.ts": "new", MANIFEST: _manifest("safe.ts")})
    assert legacy.read_text("utf-8") == content
    assert not (tmp_path / MANIFEST).exists()
    assert not (tmp_path / "safe.ts").exists()


@pytest.mark.parametrize("check", [False, True])
def test_a_stale_link_never_removes_its_handwritten_target(
    tmp_path: Path, check: bool
) -> None:
    directory = tmp_path / "custom"
    directory.mkdir()
    custom = directory / "module.py"
    custom.write_text("handwritten", encoding="utf-8")
    stale = tmp_path / "old"
    if sys.platform == "win32":
        subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", "old", "custom"],
            cwd=tmp_path,
            timeout=10,
            check=True,
        )
    else:
        stale.symlink_to(directory, target_is_directory=True)
    legacy = tmp_path / ".fastapi-streams.json"
    legacy.write_text(json.dumps({"files": ["old/module.py"]}), encoding="utf-8")
    with pytest.raises(ValueError, match="symlink"):
        _write(
            tmp_path,
            {"client.py": "new", MANIFEST: _manifest("client.py")},
            check=check,
        )
    assert custom.read_text(encoding="utf-8") == "handwritten"
    assert legacy.exists() and (stale.is_symlink() or stale.is_junction())
    assert not (tmp_path / "client.py").exists()


@pytest.mark.parametrize("old_exists", [True, False])
@pytest.mark.parametrize("content", ["first", "second"])
def test_case_only_rename_keeps_the_new_module(
    tmp_path: Path, old_exists: bool, content: str
) -> None:
    old, new = "webHooks.ts", "webhooks.ts"
    _write(tmp_path, {old: "first", MANIFEST: _manifest(old)})
    if not old_exists:
        (tmp_path / old).unlink()
    files = {new: content, MANIFEST: _manifest(new)}
    assert _write(tmp_path, files, protect_unowned=True, check=True)
    assert (tmp_path / old).exists() is old_exists
    _write(tmp_path, files, protect_unowned=True)
    assert {p.name for p in tmp_path.iterdir()} == {new, MANIFEST}
    assert (tmp_path / new).read_text() == content
    assert not _write(tmp_path, files, check=True)


def test_portable_output_names_cannot_conflict(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"webHooks.ts.*webhooks.ts"):
        _write(tmp_path, {"webhooks.ts": "a", "webHooks.ts": "b"})
    assert not list(tmp_path.iterdir())


def test_unowned_files_are_protected_by_default(tmp_path: Path) -> None:
    path = tmp_path / "custom.py"
    path.write_text("custom")
    with pytest.raises(ValueError, match="not owned"):
        write_generated_files(tmp_path, {"custom.py": "overwritten"})
    assert path.read_text() == "custom"


@pytest.mark.parametrize("failure", ["write", "manifest"])
def test_interrupted_run_can_be_retried_without_orphans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    old = _manifest("stale.ts")
    _write(tmp_path, {"stale.ts": "old", MANIFEST: old})
    new = {"a.ts": "first", "b.ts": "second", MANIFEST: _manifest("a.ts", "b.ts")}
    replace = Path.replace

    def interrupt_write(source: Path, destination: Path) -> Path:
        if (failure, destination.name) in {("write", "b.ts"), ("manifest", MANIFEST)}:
            raise OSError("interrupted")
        return replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt_write)
        with pytest.raises(OSError, match="interrupted"):
            _write(tmp_path, new, protect_unowned=True)
    assert (tmp_path / MANIFEST).read_text() == old
    snapshot = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert _write(tmp_path, new, protect_unowned=True, check=True)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == snapshot
    _write(tmp_path, new, protect_unowned=True)
    assert {p.name: p.read_text() for p in tmp_path.iterdir()} == new


def test_cleanup_failure_keeps_stale_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _manifest("stale.ts")
    _write(tmp_path, {"stale.ts": "old", MANIFEST: old})
    new = {"a.ts": "new", MANIFEST: _manifest("a.ts")}
    unlink = Path.unlink

    def interrupt_cleanup(path: Path, *, missing_ok: bool = False) -> None:
        if path.name == "stale.ts":
            raise OSError("interrupted")
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupt_cleanup)
        with pytest.raises(OSError, match="interrupted"):
            _write(tmp_path, new)
    assert (tmp_path / MANIFEST).read_text() == old
    (tmp_path / "a.ts").write_text("handwritten")
    with pytest.raises(ValueError, match="not owned"):
        _write(tmp_path, new)
    _write(tmp_path, {MANIFEST: _manifest()})
    assert (tmp_path / "a.ts").read_text() == "handwritten"
    assert not (tmp_path / "stale.ts").exists()


def test_alias_in_a_previous_manifest_cannot_remove_current_output(
    tmp_path: Path,
) -> None:
    (tmp_path / MANIFEST).write_text(_manifest("api.ts", "./api.ts"))
    (tmp_path / "api.ts").write_text("current")
    _write(tmp_path, {"api.ts": "updated", MANIFEST: _manifest("api.ts")})
    assert (tmp_path / "api.ts").read_text() == "updated"
