import argparse
import ast
import configparser
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from packaging.requirements import Requirement
from packaging.version import Version
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
_ALLOWED = frozenset({"fastapi-canon"})
_NUMBER = r"(?:0|[1-9][0-9]*)"
_VERSION = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:(?:a|b|rc){_NUMBER})?")
_REPORT = Path("dist/release-report/release.json")
_CONFIG = "release.toml"
_INDEX_POLL_INTERVAL_SECONDS = 5
_INDEX_ATTEMPTS = 25


@dataclass(frozen=True, slots=True)
class Package:
    name: str
    directory: str
    module: str
    tag_prefix: str

    def check_version(self, root: Path, expected: str) -> None:
        path = root / self.directory / self.module / "_version.py"
        tree = ast.parse(path.read_text("utf-8"))
        versions = [
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "__version__"
                for target in node.targets
            )
        ]
        if versions != [expected]:
            raise SystemExit(f"{path.name} __version__ does not match project.version")


class ReleaseChecks(BaseModel):
    metadata: str
    ci: str | None = None
    artifacts: str | None = None


class ReleaseReport(BaseModel):
    package: str
    version: str
    commit: str
    tag: str
    pypi_url: str
    checks: ReleaseChecks
    workflow_url: str | None = None
    artifacts: dict[str, str] = Field(default_factory=dict)

    def manifest(self) -> str:
        return self.model_dump_json(indent=2, exclude_defaults=True)


@dataclass(frozen=True, slots=True)
class _Changelog:
    root: Path
    directory: str

    def notes(self, version: str, *, commit: str) -> str:
        section = self.section(version)
        headings = re.findall(
            rf"^## ({_VERSION.pattern})([^\n]*)$", self._text(), re.MULTILINE
        )
        versions = [value for value, _ in headings]
        unpublished = []
        for previous, suffix in headings[versions.index(version) + 1 :]:
            if not re.search(r"\bunreleased\b", suffix, re.IGNORECASE):
                break
            unpublished.append(self.section(previous))
        if unpublished:
            section += (
                "\n\n## Included unpublished changes\n\n"
                f"The following changes are included in {version} and were not "
                "published separately.\n\n" + "\n\n".join(unpublished)
            )
        repository = _toml(self.root / _CONFIG)["repository"]
        base = (
            f"https://github.com/{repository}/blob/{commit}/"
            f"{(Path(self.directory) / 'CHANGELOG.md').as_posix()}"
        )
        return re.sub(
            r"(?P<prefix>\[[^\]\n]*\]\(<?)(?P<url>[^\s<>)]*)(?P<suffix>>?(?:\s+\"[^\"]*\")?\))",
            lambda match: (
                match["prefix"]
                + urllib.parse.urljoin(base, match["url"])
                + match["suffix"]
            ),
            section,
        )

    def section(self, version: str) -> str:
        text = self._text()
        matches = list(
            re.finditer(rf"^## {re.escape(version)}(?:\s[^\n]*)?$", text, re.MULTILINE)
        )
        if len(matches) != 1:
            raise SystemExit(
                f"Changelog must contain exactly one section for {version}"
            )
        tail = text[matches[0].start() :]
        return re.split(r"\n## ", tail, maxsplit=1)[0].strip()

    def check_breaking(self, version: str, section: str) -> None:
        target = Version(version)
        if target.major != 0 or not re.search(
            r"^### Breaking\b", section, re.MULTILINE | re.IGNORECASE
        ):
            return
        headings = re.findall(
            rf"^## ({_VERSION.pattern})(?:\s[^\n]*)?$", self._text(), re.MULTILINE
        )
        previous = next(
            (
                Version(value)
                for value in headings[headings.index(version) + 1 :]
                if not Version(value).is_prerelease
            ),
            None,
        )
        if target.micro != 0 or (
            previous is not None and target.minor != previous.minor + 1
        ):
            raise SystemExit(
                "Breaking changes before 1.0 require the next minor version with "
                "patch zero: 0.x.y -> 0.(x+1).0"
            )

    def _text(self) -> str:
        return (self.root / self.directory / "CHANGELOG.md").read_text("utf-8")


@dataclass(frozen=True, slots=True)
class _GitHub:
    repository: str

    def verify_run(self, report: ReleaseReport, root: Path) -> None:
        if os.environ.get("GITHUB_REF") != "refs/heads/main":
            raise SystemExit("Dispatch the release workflow from main")
        if os.environ.get("GITHUB_REPOSITORY") != self.repository:
            raise SystemExit("Release workflow is running in the wrong repository")
        _git(
            root,
            "merge-base",
            "--is-ancestor",
            report.commit,
            "refs/remotes/origin/main",
        )
        if _git(root, "status", "--porcelain", "--untracked-files=no"):
            raise SystemExit("Release checkout contains tracked changes")
        report.checks.ci = self.ci_url(report.commit)
        self.check_tag(report.tag, report.commit)
        if _pypi(report.package, report.version) is not None:
            raise SystemExit(
                "Version already exists on PyPI; use original run artifacts to resume"
            )
        run_id = os.environ["GITHUB_RUN_ID"]
        report.workflow_url = (
            f"https://github.com/{self.repository}/actions/runs/{run_id}"
        )

    def publish(self, report: ReleaseReport, directory: Path, manifest: Path) -> None:
        self.check_tag(report.tag, report.commit)
        existing = self.api(
            f"repos/{self.repository}/releases/tags/{report.tag}", missing_ok=True
        )
        if existing is not None:
            print("Matching GitHub release already exists")
            return
        command = [
            "gh",
            "release",
            "create",
            report.tag,
            "--repo",
            self.repository,
            "--target",
            report.commit,
            "--title",
            f"{report.package} {report.version}",
            "--notes-file",
            str(manifest.parent / "release-notes.md"),
        ]
        if any(character.isalpha() for character in report.version):
            command.append("--prerelease")
        command.extend(str(directory / filename) for filename in report.artifacts)
        command.append(str(manifest))
        _run(command)

    def ci_url(self, commit: str) -> str:
        runs = self.api(
            f"repos/{self.repository}/actions/workflows/ci.yml/runs"
            f"?head_sha={commit}&branch=main&event=push&per_page=100"
        )["workflow_runs"]
        pushes = [
            run
            for run in runs
            if (run.get("head_sha"), run.get("head_branch"), run.get("event"))
            == (commit, "main", "push")
        ]
        latest = max(pushes, key=lambda run: run["id"], default=None)
        if latest is None or latest["conclusion"] != "success":
            raise SystemExit("The exact release commit must have passed ci.yml on main")
        url: str = latest["html_url"]
        return url

    def check_tag(self, tag: str, commit: str) -> None:
        ref = self.api(f"repos/{self.repository}/git/ref/tags/{tag}", missing_ok=True)
        if ref is None:
            return
        target = ref["object"]
        while target["type"] == "tag":
            target = self.api(f"repos/{self.repository}/git/tags/{target['sha']}")[
                "object"
            ]
        if target["type"] != "commit" or target["sha"] != commit:
            raise SystemExit("Release tag already points to a different commit")

    def api(self, endpoint: str, *, missing_ok: bool = False) -> Any:
        result = subprocess.run(
            ["gh", "api", endpoint], capture_output=True, text=True, check=False
        )
        if result.returncode:
            if missing_ok and "HTTP 404" in result.stderr:
                return None
            raise SystemExit(
                f"GitHub API failed for {endpoint}: {result.stderr.strip()}"
            )
        return json.loads(result.stdout)


@dataclass(frozen=True, slots=True)
class _ReleaseRun:
    package: Package
    version: str
    manifest: Path
    directory: Path
    wait: Callable[[int], None] = time.sleep

    def validate(self, *, publish: bool, github: bool) -> ReleaseReport:
        report = validate_release(
            self.package.name, self.version, publish=publish, github=github
        )
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        self._save(report)
        changelog = _Changelog(ROOT, self.package.directory)
        notes = changelog.notes(self.version, commit=report.commit)
        (self.manifest.parent / "release-notes.md").write_text(
            notes + "\n", encoding="utf-8"
        )
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as handle:
                handle.write(f"tag={report.tag}\ncommit={report.commit}\n")
        return report

    def resume(self, command: str) -> ReleaseReport:
        report = self._load()
        hashes = artifact_hashes(self.package.name, self.version, self.directory)
        if command == "artifacts":
            report.artifacts = hashes
            report.checks.artifacts = "passed"
            self._save(report)
        elif report.artifacts != hashes:
            raise SystemExit("Artifacts differ from the verified release manifest")
        elif command == "state":
            self._print_state(report)
        elif command == "finish":
            if publication_state(report) != "complete":
                raise SystemExit("Verify the complete PyPI release before finalizing")
            hub = _GitHub(_toml(ROOT / _CONFIG)["repository"])
            hub.publish(report, self.directory, self.manifest)
        else:
            self._await_publication(report)
            verify_published(report, wait=self.wait)
        return report

    def _load(self) -> ReleaseReport:
        report = ReleaseReport.model_validate_json(self.manifest.read_text("utf-8"))
        if (
            report.package,
            report.version,
            report.commit,
            report.tag,
        ) != (
            self.package.name,
            self.version,
            _git(ROOT, "rev-parse", "HEAD"),
            self.package.tag_prefix + self.version,
        ):
            raise SystemExit(
                "Release manifest does not match the requested "
                "package/version/commit/tag"
            )
        return report

    def _save(self, report: ReleaseReport) -> None:
        self.manifest.write_text(report.manifest() + "\n", encoding="utf-8")

    def _print_state(self, report: ReleaseReport) -> None:
        state = publication_state(report)
        print(f"PyPI publication state: {state}")
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as handle:
                handle.write(f"state={state}\n")

    def _await_publication(self, report: ReleaseReport) -> None:
        for attempt in range(_INDEX_ATTEMPTS):
            if attempt:
                self.wait(_INDEX_POLL_INTERVAL_SECONDS)
            if publication_state(report) == "complete":
                return
        raise SystemExit("PyPI does not yet expose all expected artifact hashes")


def validate_release(
    name: str,
    version: str,
    *,
    root: Path = ROOT,
    publish: bool = False,
    github: bool = False,
) -> ReleaseReport:
    package = _selection(name, version, root)
    documentation = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/check_documentation.py"),
            "--root",
            str(root),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if documentation.returncode:
        raise SystemExit(documentation.stdout + documentation.stderr)
    projects = {
        key: _toml(root / value.directory / "pyproject.toml")["project"]
        for key, value in packages(root).items()
    }
    if projects[name]["name"] != name or projects[name]["version"] != version:
        raise SystemExit("Release version must match project.name and project.version")
    lock = _toml(root / "uv.lock")
    for key, item in packages(root).items():
        expected = projects[key]["version"]
        locked = [p["version"] for p in lock["package"] if p["name"] == key]
        if locked != [expected]:
            raise SystemExit(f"uv.lock does not match {key}; run uv lock")
        item.check_version(root, expected)
    root_dependencies = _toml(root / "pyproject.toml")["dependency-groups"]["dev"]
    for key in projects:
        _check_pin(root_dependencies, key, projects[key]["version"])
    reference = _toml(root / "scripts/reference-service/pyproject.toml")
    reference_canon = next(
        Requirement(value)
        for value in reference["project"]["dependencies"]
        if Requirement(value).name == "fastapi-canon"
    )
    if projects["fastapi-canon"]["version"] not in reference_canon.specifier:
        raise SystemExit("Reference service excludes the prepared Canon version")
    changelog = _Changelog(root, package.directory)
    section = changelog.section(version)
    changelog.check_breaking(version, section)
    if publish and not re.match(
        rf"## {re.escape(version)} - \d{{4}}-\d{{2}}-\d{{2}}$", section.splitlines()[0]
    ):
        raise SystemExit("Finalize the changelog date and commit it before publication")
    commit = _git(root, "rev-parse", "HEAD")
    report = ReleaseReport(
        package=name,
        version=version,
        commit=commit,
        tag=package.tag_prefix + version,
        pypi_url=f"https://pypi.org/project/{name}/{version}/",
        checks=ReleaseChecks(metadata="passed"),
    )
    if github:
        hub = _GitHub(_toml(root / _CONFIG)["repository"])
        hub.verify_run(report, root)
    return report


def packages(root: Path = ROOT) -> dict[str, Package]:
    entries = _toml(root / _CONFIG)["package"]
    selected = {
        entry["name"]: Package(
            name=entry["name"],
            directory=entry["directory"],
            module=entry["module"],
            tag_prefix=entry["tag_prefix"],
        )
        for entry in entries
    }
    if set(selected) != _ALLOWED or len(entries) != len(_ALLOWED):
        raise SystemExit("Only the Canon library distribution may be release targets")
    for name, package in selected.items():
        if package.directory != ".":
            raise SystemExit(f"Invalid package directory for {name}")
        if package.module != name.replace("-", "_"):
            raise SystemExit(f"Invalid import module for {name}")
        if package.tag_prefix != f"{name}-v":
            raise SystemExit(f"Invalid tag prefix for {name}")
    return selected


def artifact_hashes(
    name: str, version: str, directory: Path, *, root: Path = ROOT
) -> dict[str, str]:
    package = _selection(name, version, root)
    stem = f"{name.replace('-', '_')}-{version}"
    expected = {f"{stem}-py3-none-any.whl", f"{stem}.tar.gz"}
    actual = {
        path.name
        for path in directory.iterdir()
        if path.is_file() and path.name != ".gitignore"
    }
    if actual != expected:
        raise SystemExit(f"Artifact directory must contain only {sorted(expected)}")
    wheel = directory / f"{stem}-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as archive:
        paths = archive.namelist()
        metadata = archive.read(f"{stem}.dist-info/METADATA")
        _check_artifact_metadata(metadata, name, version)
        if f"{package.module}/py.typed" not in paths:
            raise SystemExit("Wheel is missing py.typed")
        for transport in ("sse", "websockets"):
            if not any(
                path.startswith(f"{package.module}/{transport}/codegen/templates/")
                for path in paths
            ):
                raise SystemExit(f"Wheel is missing {transport} codegen templates")
        entries = configparser.ConfigParser()
        entries.read_string(archive.read(f"{stem}.dist-info/entry_points.txt").decode())
        if entries["console_scripts"]["fastapi-canon"] != "fastapi_canon.cli:main":
            raise SystemExit("Wheel CLI entry point does not match Canon")
    with tarfile.open(directory / f"{stem}.tar.gz") as archive:
        member = archive.extractfile(f"{stem}/PKG-INFO")
        if member is None:
            raise SystemExit("Sdist is missing PKG-INFO")
        _check_artifact_metadata(member.read(), name, version)
        if f"{stem}/{package.module}/py.typed" not in archive.getnames():
            raise SystemExit("Sdist is missing py.typed")
    return {
        filename: hashlib.sha256((directory / filename).read_bytes()).hexdigest()
        for filename in sorted(expected)
    }


def verify_published(
    report: ReleaseReport,
    root: Path = ROOT,
    *,
    wait: Callable[[int], None] = time.sleep,
) -> None:
    combinations = [
        f"fastapi-canon{extras}=={report.version}"
        for extras in (
            "",
            "[logging]",
            "[settings]",
            "[uploads]",
            "[otel]",
            "[otel-otlp]",
            "[otel-httpx]",
            "[otel-sqlalchemy]",
            "[database]",
            "[sqlite]",
            "[sqlite,sqlmodel]",
            "[postgres]",
            "[mcp]",
            "[mcp-tasks]",
            "[uploads,codegen]",
            "[codegen,otel,mcp,uploads]",
        )
    ]
    for requirement in combinations:
        with tempfile.TemporaryDirectory(prefix="canon-pypi-") as temporary:
            environment = Path(temporary) / "venv"
            _run(["uv", "venv", "--python", sys.executable, str(environment)])
            python = environment / (
                "Scripts/python.exe" if os.name == "nt" else "bin/python"
            )
            _install_published(report, python, requirement, wait=wait)
            _run(["uv", "pip", "check", "--python", str(python)])
            selected = [report.package]
            extras = Requirement(requirement).extras
            selected.extend(
                f"--{name}"
                for name in ("codegen", "logging", "settings")
                if name in extras
            )
            if extras & {"otel", "otel-otlp", "otel-httpx", "otel-sqlalchemy"}:
                selected.append("--otel")
            if "otel-otlp" in extras:
                selected.append("--otlp")
            if "otel-httpx" in extras:
                selected.append("--httpx")
            if "otel-sqlalchemy" in extras:
                selected.append("--sqlalchemy")
            if extras & {"database", "sqlite", "postgres", "sqlmodel"}:
                selected.append("--database")
            selected.extend(
                f"--{name}" for name in ("sqlite", "sqlmodel") if name in extras
            )
            if extras & {"mcp", "mcp-tasks"}:
                selected.append("--mcp")
            if "mcp-tasks" in extras:
                selected.append("--mcp-tasks")
            if "uploads" in extras:
                selected.append("--uploads")
            _run(
                [
                    str(python),
                    "-I",
                    str(root / "scripts/smoke_installed.py"),
                    *selected,
                ],
                cwd=Path(temporary),
            )


def publication_state(report: ReleaseReport) -> str:
    published = _pypi(report.package, report.version)
    if published is None:
        return "absent"
    expected = report.artifacts
    if not published or any(
        expected.get(name) != digest for name, digest in published.items()
    ):
        raise SystemExit(
            "PyPI already contains unexpected files or different artifact hashes"
        )
    return "complete" if published == expected else "partial"


def _main() -> None:
    parser = argparse.ArgumentParser(description="Prepare and verify Canon releases")
    parser.add_argument(
        "command", choices=("validate", "artifacts", "state", "verify-pypi", "finish")
    )
    parser.add_argument("--package", required=True, choices=sorted(_ALLOWED))
    parser.add_argument("--version", required=True)
    parser.add_argument("--github", action="store_true")
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--directory", type=Path, default=ROOT / "dist/release")
    parser.add_argument("--report", type=Path, default=ROOT / _REPORT)
    args = parser.parse_args()
    try:
        package = _selection(args.package, args.version, ROOT)
        run = _ReleaseRun(package, args.version, args.report, args.directory)
        if args.command == "validate":
            report = run.validate(publish=args.publish, github=args.github)
        else:
            report = run.resume(args.command)
        print(report.manifest())
        if (summary := os.environ.get("GITHUB_STEP_SUMMARY")) and args.command in {
            "artifacts",
            "finish",
        }:
            with Path(summary).open("a", encoding="utf-8") as handle:
                handle.write(f"### {report.package} {report.version}\n\n")
                handle.write(f"Commit: `{report.commit}`\n\nTag: `{report.tag}`\n\n")
                for filename, digest in report.artifacts.items():
                    handle.write(f"- `{filename}`: SHA-256 `{digest}`\n")
    except (
        ValueError,
        KeyError,
        OSError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Release check failed: {error}\n")


def _selection(name: str, version: str, root: Path) -> Package:
    if name not in _ALLOWED:
        raise SystemExit("Only the Canon library distribution may be released")
    if _VERSION.fullmatch(version) is None:
        raise SystemExit("Use X.Y.Z or a canonical prerelease such as X.Y.Zrc1")
    return packages(root)[name]


def _check_pin(dependencies: list[str], name: str, version: str) -> None:
    found = [
        Requirement(value) for value in dependencies if Requirement(value).name == name
    ]
    if len(found) != 1 or str(found[0].specifier) != f"=={version}":
        raise SystemExit(f"Dependency pin must be {name}=={version}")


def _check_artifact_metadata(content: bytes, name: str, version: str) -> None:
    parser = BytesParser()
    metadata = parser.parsebytes(content)
    if metadata["Name"] != name or metadata["Version"] != version:
        raise SystemExit("Artifact metadata does not match the release target")
    if name != "fastapi-canon":
        forbidden = _ALLOWED - {name}
        if any(
            Requirement(value).name in forbidden
            for value in metadata.get_all("Requires-Dist", [])
        ):
            raise SystemExit("Extensions must not depend on Canon or each other")


def _install_published(
    report: ReleaseReport,
    python: Path,
    requirement: str,
    *,
    wait: Callable[[int], None],
) -> None:
    command = [
        "uv",
        "pip",
        "install",
        "--python",
        str(python),
        requirement,
        "httpx>=0.28",
    ]
    missing = f"there is no version of {report.package}=={report.version}"
    for attempt in range(_INDEX_ATTEMPTS):
        if attempt:
            wait(_INDEX_POLL_INTERVAL_SECONDS)
        result = subprocess.run(
            command, cwd=ROOT, stderr=subprocess.PIPE, text=True, check=False
        )
        if (
            result.returncode == 0
            or attempt == _INDEX_ATTEMPTS - 1
            or missing not in result.stderr
        ):
            print(result.stderr, file=sys.stderr, end="")
            result.check_returncode()
            return
        print(f"Waiting for {requirement} on PyPI (attempt {attempt + 1})", flush=True)
        if attempt == 0:
            command = [*command, "--refresh-package", report.package]


def _pypi(name: str, version: str) -> dict[str, str] | None:
    try:
        with urllib.request.urlopen(
            f"https://pypi.org/pypi/{name}/{version}/json", timeout=30
        ) as response:
            document = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    return {item["filename"]: item["digests"]["sha256"] for item in document["urls"]}


def _git(root: Path, *arguments: str) -> str:
    return subprocess.check_output(["git", *arguments], cwd=root, text=True).strip()


def _toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text("utf-8"))


def _run(command: list[str], *, cwd: Path = ROOT) -> None:
    subprocess.run(command, cwd=cwd, check=True)


if __name__ == "__main__":
    _main()
