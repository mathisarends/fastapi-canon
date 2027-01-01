import argparse
import json
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

_ROOT = Path(__file__).resolve().parents[1]
_PACKAGES = {
    item["name"]: (item["directory"], item["module"])
    for item in tomllib.loads((_ROOT / "release.toml").read_text("utf-8"))["package"]
}


def _main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify independently installed wheels"
    )
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument(
        "--dependencies", choices=("latest", "minimum"), default="latest"
    )
    args = parser.parse_args()
    wheels = {}
    projects = {}
    results = []
    for name, (directory, module) in _PACKAGES.items():
        output = _ROOT / "dist" / name
        project = tomllib.loads(
            (_ROOT / directory / "pyproject.toml").read_text("utf-8")
        )["project"]
        projects[name] = project
        if args.artifacts and list(
            args.artifacts.glob(f"{name.replace('-', '_')}-{project['version']}-*.whl")
        ):
            output = args.artifacts.resolve()
        else:
            _run("uv", "build", "--package", name, "--out-dir", str(output))
        (wheel,) = output.glob(f"{name.replace('-', '_')}-{project['version']}-*.whl")
        with zipfile.ZipFile(wheel) as artifact:
            assert f"{module}/py.typed" in artifact.namelist()
            assert f"{module}/composition/inputs.pyi" in artifact.namelist()
            assert not any(path.endswith("uv.lock") for path in artifact.namelist())
        (sdist,) = output.glob(f"{name.replace('-', '_')}-{project['version']}.tar.gz")
        _run(sys.executable, "-m", "twine", "check", "--strict", str(wheel), str(sdist))
        wheels[name] = str(wheel)

    combinations = tuple(
        ("fastapi-canon" + (f"[{extras}]" if extras else ""),)
        for extras in (
            "",
            "server",
            "logging",
            "settings",
            "uploads",
            "otel",
            "otel-otlp",
            "otel-httpx",
            "otel-sqlalchemy",
            "database",
            "database,sqlite",
            "database,sqlite,sqlmodel",
            "database,postgres",
            "codegen",
            "uploads,codegen",
            "mcp",
            "mcp-tasks",
            "codegen,otel,mcp,uploads",
        )
    )
    for requirements in combinations:
        with tempfile.TemporaryDirectory(prefix="canon-artifacts-") as temporary:
            environment = Path(temporary) / "venv"
            _run("uv", "venv", "--python", args.python, str(environment))
            python = environment / (
                "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
            )
            artifacts = []
            for requirement in requirements:
                name, _, extras = requirement.partition("[")
                artifacts.append(wheels[name] + (f"[{extras}" if extras else ""))
            constraints = (
                _minimum_dependencies(requirements, projects)
                if args.dependencies == "minimum"
                else []
            )
            _run(
                "uv",
                "pip",
                "install",
                "--python",
                str(python),
                *(["--resolution", "lowest-direct"] if constraints else []),
                *artifacts,
                *constraints,
                "httpx>=0.28",
            )
            _run("uv", "pip", "check", "--python", str(python))
            extras = Requirement(requirements[0]).extras
            _run(
                str(python),
                "-I",
                str(_ROOT / "scripts/smoke_installed.py"),
                "fastapi-canon",
                *(["--codegen"] if "codegen" in extras else []),
                *(["--server"] if "server" in extras else []),
                *(["--logging"] if "logging" in extras else []),
                *(["--settings"] if "settings" in extras else []),
                *(
                    ["--otel"]
                    if extras & {"otel", "otel-otlp", "otel-httpx", "otel-sqlalchemy"}
                    else []
                ),
                *(["--otlp"] if "otel-otlp" in extras else []),
                *(["--httpx"] if "otel-httpx" in extras else []),
                *(["--sqlalchemy"] if "otel-sqlalchemy" in extras else []),
                *(["--database"] if "database" in extras else []),
                *(["--sqlite"] if "sqlite" in extras else []),
                *(["--sqlmodel"] if "sqlmodel" in extras else []),
                *(["--mcp"] if extras & {"mcp", "mcp-tasks"} else []),
                *(["--mcp-tasks"] if "mcp-tasks" in extras else []),
                *(["--uploads"] if "uploads" in extras else []),
                cwd=Path(temporary),
                timeout_seconds=120,
            )
            installed = subprocess.check_output(
                ["uv", "pip", "list", "--python", str(python), "--format", "json"],
                text=True,
            )
            results.append(
                {"requirements": requirements, "installed": json.loads(installed)}
            )
    if args.dependencies == "latest":
        _check_reference(wheels["fastapi-canon"], args.python)
    report = _ROOT / "dist" / f"compatibility-{args.dependencies}.json"
    report.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"Compatibility results: {report}", flush=True)


def _minimum_dependencies(requirements: tuple[str, ...], projects: dict) -> list[str]:
    lower_bounds: dict[str, Version] = {}
    dependencies = []
    for selected in requirements:
        requirement = Requirement(selected)
        project = projects[requirement.name]
        dependencies.extend(project["dependencies"])
        for extra in requirement.extras:
            dependencies.extend(project["optional-dependencies"][extra])
    parsed = [Requirement(dependency) for dependency in dependencies]
    for dependency in parsed:
        if dependency.name in _PACKAGES:
            continue
        if dependency.marker is not None:
            raise SystemExit(
                f"Minimum matrix needs explicit marker handling: {dependency}"
            )
        bounds = [
            Version(specifier.version)
            for specifier in dependency.specifier
            if specifier.operator in (">=", "==")
        ]
        if not bounds:
            raise SystemExit(f"No inclusive minimum for {dependency}")
        lower_bounds[dependency.name] = max(
            *bounds, lower_bounds.get(dependency.name, Version("0"))
        )
    for dependency in parsed:
        if (
            dependency.name in lower_bounds
            and lower_bounds[dependency.name] not in dependency.specifier
        ):
            raise SystemExit(f"Minimum bounds conflict with {dependency}")
    return [f"{name}>={version}" for name, version in sorted(lower_bounds.items())]


def _check_reference(canon_wheel: str, python_version: str) -> None:
    reference = _ROOT / "scripts/reference-service"
    project = tomllib.loads((reference / "pyproject.toml").read_text("utf-8"))[
        "project"
    ]
    output = _ROOT / "dist/reference-service"
    _run("uv", "build", str(reference), "--out-dir", str(output))
    (wheel,) = output.glob(f"fastapi_canon_reference-{project['version']}-*.whl")
    with tempfile.TemporaryDirectory(prefix="canon-reference-") as temporary:
        environment = Path(temporary) / "venv"
        _run("uv", "venv", "--python", python_version, str(environment))
        python = environment / (
            "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        )
        _run(
            "uv",
            "pip",
            "install",
            "--python",
            str(python),
            canon_wheel,
            str(wheel),
            "alembic>=1.14,<2",
            "httpx>=0.28",
            "pytest>=8.3",
            "pytest-asyncio>=1",
            "httpx2>=2.12,<3",
        )
        _run("uv", "pip", "check", "--python", str(python))
        _run(
            str(python),
            "-I",
            "-c",
            "import app, fastapi_canon, importlib.util, sys; from pathlib import Path; "
            "assert Path(app.__file__).resolve().is_relative_to(Path(sys.prefix)); "
            "assert Path(fastapi_canon.__file__).resolve()"
            ".is_relative_to(Path(sys.prefix)); "
            "assert importlib.util.find_spec('fastapi_canon.sse') "
            "is not None; "
            "assert importlib.util.find_spec('fastapi_canon.websockets') "
            "is not None",
            cwd=Path(temporary),
        )

        _run(
            str(python),
            "-I",
            "-m",
            "pytest",
            "-q",
            "-c",
            str(reference / "pyproject.toml"),
            str(reference / "tests"),
            cwd=Path(temporary),
        )
        _run(
            "uv",
            "pip",
            "install",
            "--python",
            str(python),
            canon_wheel + "[otel]",
            str(wheel) + "[otel]",
        )
        _run("uv", "pip", "check", "--python", str(python))
        _run(
            str(python),
            "-I",
            "-m",
            "pytest",
            "-q",
            "-c",
            str(reference / "pyproject.toml"),
            str(reference / "tests/test_telemetry.py"),
            str(reference / "tests/test_telemetry_demo.py"),
            cwd=Path(temporary),
        )


def _run(
    *command: str, cwd: Path = _ROOT, timeout_seconds: float | None = None
) -> None:
    print(" ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True, timeout=timeout_seconds)


if __name__ == "__main__":
    _main()
