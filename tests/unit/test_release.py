import importlib.util
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

_spec = importlib.util.spec_from_file_location(
    "canon_release", Path(__file__).resolve().parents[2] / "scripts/release.py"
)
assert _spec is not None and _spec.loader is not None
release = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = release
_spec.loader.exec_module(release)

_RELEASE_VERSION = tomllib.loads((release.ROOT / "pyproject.toml").read_text("utf-8"))[
    "project"
]["version"]


@pytest.fixture(scope="module")
def release_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("release-template")
    files = [
        "release.toml",
        "pyproject.toml",
        "uv.lock",
        "reference-service/pyproject.toml",
        "docs/03-streaming.md",
        "fastapi_canon/_version.py",
        "fastapi_canon/__init__.py",
    ]
    for package in release.packages().values():
        files.extend(
            [
                f"{package.directory}/pyproject.toml",
                f"{package.directory}/CHANGELOG.md",
            ]
        )
        if package.name != "fastapi-canon":
            files.append(f"{package.directory}/{package.module}/__init__.py")
    for name in files:
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(release.ROOT / name, destination)
    for arguments in [
        ["init", "--initial-branch=main"],
        ["add", "."],
        [
            "-c",
            "user.name=Release Test",
            "-c",
            "user.email=release@example.test",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "Prepared sources",
        ],
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
    ]:
        subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True)
    return root


@pytest.fixture
def release_repo(release_template: Path, tmp_path: Path) -> Path:
    return shutil.copytree(release_template, tmp_path / "repo")


def test_release_rejects_stale_installation_docs(release_repo: Path) -> None:
    path = release_repo / "docs/03-streaming.md"
    path.write_text("uv add fastapi-streams==0.0.1", encoding="utf-8")
    with pytest.raises(SystemExit, match="install fastapi-canon extras"):
        release.validate_release("fastapi-canon", _RELEASE_VERSION, root=release_repo)


@pytest.mark.parametrize(
    ("target_date", "previous_date"),
    [("unreleased", "unreleased"), ("2026-11-01", "unreleased")],
)
def test_release_cli_includes_unpublished_predecessor_migrations(
    release_repo: Path, target_date: str, previous_date: str
) -> None:
    notes = _validate_with_cli(release_repo, target_date, previous_date)
    assert "Regenerate SDKs." in notes
    assert "Consolidation migration" in notes
    assert "Included unpublished changes" in notes
    assert "docs/package-migration.md" in notes
    assert "Already published changes" not in notes


def test_release_cli_excludes_published_predecessor_migrations(
    release_repo: Path,
) -> None:
    notes = _validate_with_cli(release_repo, "unreleased", "2026-10-31")
    assert "Regenerate SDKs." in notes
    assert "Consolidation migration" not in notes
    assert "Already published changes" not in notes


def test_release_notes_resolve_links_against_the_release_commit(
    release_repo: Path,
) -> None:
    package = release.packages(release_repo)["fastapi-canon"]
    commit = "a" * 40
    path = release_repo / package.directory / "CHANGELOG.md"
    path.write_text(
        "## 0.5.4 - 2026-10-25\n\n[Migration guide](docs/package-migration.md)\n",
        encoding="utf-8",
    )
    original = path.read_bytes()
    notes = release._Changelog(release_repo, package.directory).notes(
        "0.5.4", commit=commit
    )
    assert (
        f"https://github.com/mathisarends/fastapi-canon/blob/{commit}/"
        "docs/package-migration.md"
    ) in notes
    assert "../fastapi-streams" not in notes
    assert path.read_bytes() == original


def test_release_notes_retain_external_links_titles_and_fragments(
    release_repo: Path,
) -> None:
    package = release.packages(release_repo)["fastapi-canon"]
    path = release_repo / package.directory / "CHANGELOG.md"
    path.write_text(
        "## 0.4.0 - 2026-10-18\n\n"
        '[Guide](docs/codegen.md#validation "Read this")\n'
        "[Evidence](docs/releases.md#verified)\n"
        "[Section](#upgrade)\n"
        "[External](https://example.test/docs#part)\n"
        "[Email](mailto:maintainer@example.test)\n",
        encoding="utf-8",
    )
    commit = "b" * 40
    notes = release._Changelog(release_repo, package.directory).notes(
        "0.4.0", commit=commit
    )
    base = f"https://github.com/mathisarends/fastapi-canon/blob/{commit}"
    assert f'{base}/docs/codegen.md#validation "Read this"' in notes
    assert f"{base}/docs/releases.md#verified" in notes
    assert f"{base}/CHANGELOG.md#upgrade" in notes
    assert "[External](https://example.test/docs#part)" in notes
    assert "[Email](mailto:maintainer@example.test)" in notes


@pytest.mark.parametrize(
    "heading", ["Breaking changes", "Breaking generated-code changes"]
)
@pytest.mark.parametrize(
    ("version", "previous"),
    [("0.2.0", "0.1.0"), ("0.2.0", "0.1.1"), ("0.2.0rc1", "0.1.0")],
)
def test_breaking_pre_one_releases_accept_next_minor(
    tmp_path: Path, heading: str, version: str, previous: str
) -> None:
    changelog = _breaking_changelog(tmp_path, heading, version, previous)
    section = changelog.section(version)
    assert changelog.check_breaking(version, section) is None


@pytest.mark.parametrize(
    "heading", ["Breaking changes", "Breaking generated-code changes"]
)
@pytest.mark.parametrize(
    ("version", "previous"),
    [("0.1.1", "0.1.0"), ("0.1.2", "0.1.1"), ("0.2.1", "0.1.0"), ("0.3.0", "0.1.0")],
)
def test_breaking_pre_one_releases_reject_other_versions(
    tmp_path: Path, heading: str, version: str, previous: str
) -> None:
    changelog = _breaking_changelog(tmp_path, heading, version, previous)
    section = changelog.section(version)
    with pytest.raises(SystemExit, match="next minor version with patch zero"):
        changelog.check_breaking(version, section)


def test_release_validates_sources_without_importing_business_modules(
    release_repo: Path,
) -> None:
    name = "fastapi-canon"
    version = _RELEASE_VERSION
    package = release.packages(release_repo)[name]
    module = release_repo / package.directory / package.module / "__init__.py"
    module.write_text(
        module.read_text("utf-8") + '\nraise RuntimeError("do not execute")\n',
        encoding="utf-8",
    )
    result = release.validate_release(name, version, root=release_repo)
    assert result.tag == f"{name}-v{version}"
    assert len(result.commit) == 40


@pytest.mark.parametrize(
    "version",
    ["0.1", "v0.1.0", "00.1.0", "0.1.0rc01", "0.1.0+local", "0.1.0;echo unsafe"],
)
def test_release_rejects_noncanonical_versions(
    release_repo: Path, version: str
) -> None:
    with pytest.raises(SystemExit, match="canonical prerelease"):
        release.validate_release("fastapi-canon", version, root=release_repo)


@pytest.mark.parametrize(
    "name",
    [
        "canon-workspace",
        "fastapi-canon-reference",
        "arbitrary",
        "fastapi-streams",
        "fastapi-rpckit",
        "fastapi-webrtc",
    ],
)
def test_release_excludes_nonlibrary_targets(release_repo: Path, name: str) -> None:
    with pytest.raises(SystemExit, match="Only the Canon library"):
        release.validate_release(name, "0.1.0", root=release_repo)


@pytest.mark.parametrize(
    ("path", "before", "after", "message"),
    [
        ("uv.lock", f'version = "{_RELEASE_VERSION}"', 'version = "0.4.0"', "uv.lock"),
        (
            "fastapi_canon/_version.py",
            f'__version__ = "{_RELEASE_VERSION}"',
            '__version__ = "9.9.9"',
            "__version__",
        ),
        ("pyproject.toml", f"=={_RELEASE_VERSION}", "==0.0.1", "Dependency pin"),
        (
            "reference-service/pyproject.toml",
            "fastapi-canon[settings,sqlite]>=",
            "fastapi-canon[settings,sqlite]<",
            "Reference service",
        ),
        ("CHANGELOG.md", f"## {_RELEASE_VERSION} -", "## 9.9.9 -", "Changelog"),
    ],
)
def test_release_rejects_inconsistent_metadata(
    release_repo: Path, path: str, before: str, after: str, message: str
) -> None:
    target = release_repo / path
    original = target.read_text("utf-8")
    assert before in original
    target.write_text(original.replace(before, after), encoding="utf-8")
    with pytest.raises(SystemExit, match=message):
        release.validate_release("fastapi-canon", _RELEASE_VERSION, root=release_repo)


def test_pypi_hashes_can_take_a_minute_to_appear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[int] = []
    report = _report("0.6.0", {"wheel.whl": "a", "source.tar.gz": "b"})
    monkeypatch.setattr(
        release,
        "_pypi",
        lambda name, version: (
            report.artifacts if sum(waits) >= 60 else {"wheel.whl": "a"}
        ),
    )
    run = release._ReleaseRun(
        release.packages()["fastapi-canon"],
        report.version,
        tmp_path / "release.json",
        tmp_path,
        wait=waits.append,
    )
    run._await_publication(report)
    assert sum(waits) == 60


def test_public_verify_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    index_waits: list[int] = []
    commands: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        if command[:3] == ["uv", "pip", "install"] and not index_waits:
            error = (
                "Because there is no version of fastapi-canon==0.6.0 and you require"
            )
            return subprocess.CompletedProcess(command, 1, stderr=error)
        return subprocess.CompletedProcess(command, 0, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    release.verify_published(_report("0.6.0"), wait=index_waits.append)
    installs = [
        command for command in commands if command[:3] == ["uv", "pip", "install"]
    ]
    assert index_waits == [5]
    assert len(installs) == 17
    assert installs[1] == [*installs[0], "--refresh-package", "fastapi-canon"]
    assert any("fastapi-canon[logging]==0.6.0" in command for command in installs)
    assert any("fastapi-canon[settings]==0.6.0" in command for command in installs)
    assert any("fastapi-canon[uploads]==0.6.0" in command for command in installs)
    assert any(
        "fastapi-canon[uploads,codegen]==0.6.0" in command for command in installs
    )
    assert any("fastapi-canon[otel]==0.6.0" in command for command in installs)
    assert any("fastapi-canon[otel-otlp]==0.6.0" in command for command in installs)
    assert any("fastapi-canon[otel-httpx]==0.6.0" in command for command in installs)
    assert any(
        "fastapi-canon[otel-sqlalchemy]==0.6.0" in command for command in installs
    )
    assert any("fastapi-canon[database]==0.6.0" in command for command in installs)
    assert any("fastapi-canon[sqlite]==0.6.0" in command for command in installs)
    assert any(
        "fastapi-canon[sqlite,sqlmodel]==0.6.0" in command for command in installs
    )
    assert any("fastapi-canon[postgres]==0.6.0" in command for command in installs)
    assert any("fastapi-canon==0.6.0" in command for command in installs)
    assert any("fastapi-canon[mcp]==0.6.0" in command for command in installs)
    assert any("fastapi-canon[mcp-tasks]==0.6.0" in command for command in installs)
    assert any(
        "fastapi-canon[codegen,otel,mcp,uploads]==0.6.0" in command
        for command in installs
    )
    smokes = [command for command in commands if "-I" in command]
    assert [command[3:] for command in smokes] == [
        ["fastapi-canon"],
        ["fastapi-canon", "--logging"],
        ["fastapi-canon", "--settings"],
        ["fastapi-canon", "--uploads"],
        ["fastapi-canon", "--otel"],
        ["fastapi-canon", "--otel", "--otlp"],
        ["fastapi-canon", "--otel", "--httpx"],
        ["fastapi-canon", "--otel", "--sqlalchemy"],
        ["fastapi-canon", "--database"],
        ["fastapi-canon", "--database", "--sqlite"],
        ["fastapi-canon", "--database", "--sqlite", "--sqlmodel"],
        ["fastapi-canon", "--database"],
        ["fastapi-canon", "--mcp"],
        ["fastapi-canon", "--mcp", "--mcp-tasks"],
        ["fastapi-canon", "--codegen", "--uploads"],
        [
            "fastapi-canon",
            "--codegen",
            "--otel",
            "--mcp",
            "--uploads",
        ],
    ]


@pytest.mark.parametrize(
    ("missing", "attempts"),
    [("fastapi-canon==0.6.0", 25), ("httpx==0.28.0", 1)],
)
def test_public_install_stops_on_failure(
    monkeypatch: pytest.MonkeyPatch, missing: str, attempts: int
) -> None:
    index_waits: list[int] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if command[:2] == ["uv", "venv"]:
            return subprocess.CompletedProcess(command, 0)
        assert command[:3] == ["uv", "pip", "install"]
        return subprocess.CompletedProcess(
            command,
            1,
            stderr=f"Because there is no version of {missing} and you require",
        )

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        release.verify_published(_report("0.6.0"), wait=index_waits.append)
    assert len(index_waits) == attempts - 1


def test_publication_requires_final_changelog(release_repo: Path) -> None:
    changelog = release_repo / "CHANGELOG.md"
    lines = changelog.read_text("utf-8").splitlines()
    heading = next(
        index
        for index, line in enumerate(lines)
        if line.startswith(f"## {_RELEASE_VERSION}")
    )
    lines[heading] = f"## {_RELEASE_VERSION} (unreleased)"
    changelog.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="Finalize the changelog"):
        release.validate_release(
            "fastapi-canon", _RELEASE_VERSION, root=release_repo, publish=True
        )


def test_publication_accepts_final_changelog(release_repo: Path) -> None:
    changelog = release_repo / "CHANGELOG.md"
    source = changelog.read_text("utf-8")
    changelog.write_text(
        source.replace(
            f"## {_RELEASE_VERSION} - unreleased", f"## {_RELEASE_VERSION} - 2026-12-21"
        ),
        encoding="utf-8",
    )
    report = release.validate_release(
        "fastapi-canon", _RELEASE_VERSION, root=release_repo, publish=True
    )
    assert report.version == _RELEASE_VERSION


def test_github_release_rejects_former_repository(
    release_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_REPOSITORY", "mathisarends/canon")
    monkeypatch.setattr(
        release._GitHub,
        "api",
        lambda self, endpoint: pytest.fail("Do not contact the former home"),
    )
    with pytest.raises(SystemExit, match="wrong repository"):
        release.validate_release(
            "fastapi-canon", _RELEASE_VERSION, root=release_repo, github=True
        )


def test_github_release_requires_successful_ci_for_exact_commit(
    release_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_REPOSITORY", "mathisarends/fastapi-canon")
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setattr(
        release._GitHub, "api", lambda self, endpoint: {"workflow_runs": []}
    )
    with pytest.raises(SystemExit, match="exact release commit"):
        release.validate_release(
            "fastapi-canon", _RELEASE_VERSION, root=release_repo, github=True
        )


@pytest.fixture
def release_workflow(release_repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_REPOSITORY", "mathisarends/fastapi-canon")
    monkeypatch.setenv("GITHUB_RUN_ID", "123")

    def github(self: object, endpoint: str, **kwargs: bool) -> object:
        return (
            {
                "workflow_runs": [
                    {
                        "id": 1,
                        "conclusion": "success",
                        "html_url": "https://example.test/ci",
                        "head_sha": subprocess.check_output(
                            ["git", "rev-parse", "HEAD"], cwd=release_repo, text=True
                        ).strip(),
                        "head_branch": "main",
                        "event": "push",
                    }
                ]
            }
            if "actions/workflows" in endpoint
            else None
        )

    monkeypatch.setattr(release._GitHub, "api", github)
    return release_repo


def test_existing_pypi_version(
    release_workflow: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release, "_pypi", lambda name, version: {})
    with pytest.raises(SystemExit, match="already exists on PyPI"):
        release.validate_release(
            "fastapi-canon", _RELEASE_VERSION, root=release_workflow, github=True
        )


def test_validation_records_the_workflow_run(
    release_workflow: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release, "_pypi", lambda name, version: None)

    report = release.validate_release(
        "fastapi-canon", _RELEASE_VERSION, root=release_workflow, github=True
    )

    assert report.checks.ci == "https://example.test/ci"
    assert (
        report.workflow_url
        == "https://github.com/mathisarends/fastapi-canon/actions/runs/123"
    )


# smelt: ignore[tests/excess-patches] -- replaces the artifacts and the PyPI request
def test_verified_artifacts_decide_the_publication_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hashes = {"wheel.whl": "a", "source.tar.gz": "b"}
    monkeypatch.setattr(release, "artifact_hashes", lambda *_: hashes)
    monkeypatch.setattr(release, "_pypi", lambda name, version: {"wheel.whl": "a"})
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    package = release.packages()["fastapi-canon"]
    manifest = tmp_path / "release.json"
    report = _report(_RELEASE_VERSION).model_copy(
        update={
            "commit": release._git(release.ROOT, "rev-parse", "HEAD"),
            "tag": package.tag_prefix + _RELEASE_VERSION,
        }
    )
    manifest.write_text(report.manifest(), encoding="utf-8")
    run = release._ReleaseRun(package, _RELEASE_VERSION, manifest, tmp_path)

    with pytest.raises(SystemExit, match="Artifacts differ"):
        run.resume("state")
    run.resume("artifacts")
    assert run.resume("state").artifacts == hashes

    assert (tmp_path / "output").read_text("utf-8") == "state=partial\n"


@pytest.mark.parametrize(
    ("published", "expected"),
    [
        (None, "absent"),
        ({"wheel.whl": "a"}, "partial"),
        ({"wheel.whl": "a", "source.tar.gz": "b"}, "complete"),
    ],
)
def test_publication_resume_classifies_only_matching_original_artifacts(
    monkeypatch: pytest.MonkeyPatch, published: dict[str, str] | None, expected: str
) -> None:
    monkeypatch.setattr(release, "_pypi", lambda name, version: published)
    report = _report("0.1.0", {"wheel.whl": "a", "source.tar.gz": "b"})
    assert release.publication_state(report) == expected


def test_publication_resume_rejects_different_pypi_hashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        release, "_pypi", lambda name, version: {"wheel.whl": "unexpected"}
    )
    with pytest.raises(SystemExit, match="different artifact hashes"):
        release.publication_state(_report("0.1.0", {"wheel.whl": "expected"}))


def test_release_workflow_keeps_dry_run_without_publish_permissions() -> None:
    source = (release.ROOT / ".github/workflows/release.yml").read_text("utf-8")
    prepare = source.split("  prepare:", 1)[1].split("  publish:", 1)[0]
    assert "id-token: write" not in prepare
    assert "contents: write" not in prepare
    assert "default: true" in source
    assert "if: ${{ !inputs.dry_run }}" in source
    assert "environment:\n      name: pypi" in source


def test_artifact_validation_rejects_unrelated_uploads(tmp_path: Path) -> None:
    (tmp_path / "unrelated.whl").write_bytes(b"not a release")
    with pytest.raises(SystemExit, match="must contain only"):
        release.artifact_hashes("fastapi-canon", "0.2.0", tmp_path)


def _report(version: str, artifacts: dict[str, str] | None = None) -> Any:
    return release.ReleaseReport(
        package="fastapi-canon",
        version=version,
        commit="0" * 40,
        tag=f"fastapi-canon-v{version}",
        pypi_url=f"https://pypi.org/project/fastapi-canon/{version}/",
        checks=release.ReleaseChecks(metadata="passed"),
        artifacts=artifacts or {},
    )


def _validate_with_cli(release_repo: Path, target_date: str, previous_date: str) -> str:
    scripts = release_repo / "scripts"
    scripts.mkdir()
    shutil.copyfile(release.ROOT / "scripts/release.py", scripts / "release.py")
    shutil.copyfile(
        release.ROOT / "scripts/check_documentation.py",
        scripts / "check_documentation.py",
    )
    changelog = release_repo / "CHANGELOG.md"
    source = (
        f"# Changelog\n\n## {_RELEASE_VERSION} - {target_date}\n\n### Fixed\n\n"
        "- Regenerate SDKs.\n\n"
        f"## 0.40.0 - {previous_date}\n\n### Breaking changes\n\n"
        "- Consolidation migration: replace old packages and imports.\n"
        "- [Migration](docs/package-migration.md).\n\n"
        "## 0.16.0 - 2026-10-25\n\n- Already published changes.\n"
    )
    changelog.write_text(source, encoding="utf-8")
    report = release_repo / "dist/report/release.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(scripts / "release.py"),
            "validate",
            "--package",
            "fastapi-canon",
            "--version",
            _RELEASE_VERSION,
            "--report",
            str(report),
        ],
        cwd=release_repo,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert changelog.read_text("utf-8") == source
    return (report.parent / "release-notes.md").read_text("utf-8")


def _breaking_changelog(
    tmp_path: Path, heading: str, version: str, previous: str
) -> Any:
    (tmp_path / "CHANGELOG.md").write_text(
        f"# Changelog\n\n## {version} - unreleased\n\n### {heading}\n\n"
        f"- Changed inputs.\n\n## {previous} - 2026-10-17\n\n- Previous release.\n",
        encoding="utf-8",
    )
    return release._Changelog(tmp_path, ".")
