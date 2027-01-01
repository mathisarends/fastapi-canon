import argparse
import json
import os
import sys
from pathlib import PurePosixPath

_STANDARD = {"static", "types", "clients", "python", "postgres", "telemetry"}
_FULL = _STANDARD | {"dependencies", "full"}


def _main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Select GitHub Actions checks from a PR diff, "
            "including both sides of renames."
        )
    )
    parser.add_argument("--full", action="store_true")
    if parser.parse_args().full:
        checks = _FULL
    else:
        checks = set()
        for filename in sys.stdin.buffer.read().split(b"\0"):
            if filename:
                checks.update(_checks_for(PurePosixPath(os.fsdecode(filename))))
    print(json.dumps(sorted(checks)))


def _checks_for(path: PurePosixPath) -> set[str]:  # noqa: C901, PLR0911 -- one branch per path group
    parts = path.parts
    if parts[0] == ".smelt" or parts in {
        ("README.md",),
        ("AGENTS.md",),
        ("smelt.yml",),
    }:
        return {"static"}
    if parts[0] == "docs" and path.suffix == ".md":
        return {"static"}
    if parts == ("LICENSE",):
        return set()
    if path.suffix == ".md" and (len(parts) == 1 or parts[0] == "tickets"):
        return set()
    if parts in {("pyproject.toml",), ("uv.lock",), ("release.toml",)} or parts == (
        "scripts",
        "reference-service",
        "pyproject.toml",
    ):
        return _STANDARD | {"dependencies"}
    if parts[:3] == ("tests", "fixtures", "sse") and parts[3:4] in {
        ("generated",),
        ("generated_python",),
    }:
        return {"static", "types", "python", "clients"}
    if parts in {("package.json",), ("pnpm-lock.yaml",)}:
        return {"static", "types", "python", "clients"}
    if parts[:2] == ("tests", "typescript"):
        return {"static", "clients", "python"}
    suites = {("tests", name) for name in ("unit", "integration", "contract")}
    if parts[:2] in suites and path.match("test_*.py"):
        checks = {"static", "types", "python"}
        if parts[:4] == ("tests", "integration", "integrations", "database"):
            checks.add("postgres")
        return checks
    if parts[0] == "fastapi_canon" or parts[:2] == (
        "scripts",
        "reference-service",
    ):
        if parts[:2] in {
            ("fastapi_canon", "checks"),
            ("fastapi_canon", "codegen"),
        } or parts[:3] in {
            ("fastapi_canon", "sse", "codegen"),
            ("fastapi_canon", "websockets", "codegen"),
        }:
            return {"static", "types", "python", "clients"}
        return _STANDARD
    return _FULL


if __name__ == "__main__":
    _main()
