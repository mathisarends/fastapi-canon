"""Select GitHub Actions checks from a PR diff, including both sides of renames."""

import argparse
import json
import os
import sys
from pathlib import PurePosixPath

_STANDARD = {"static", "types", "clients", "python", "postgres", "telemetry"}
_FULL = _STANDARD | {"browser", "dependencies", "full"}


def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true")
    if parser.parse_args().full:
        checks = _FULL
    else:
        checks = set()
        for filename in sys.stdin.buffer.read().split(b"\0"):
            if filename:
                checks.update(_checks_for(PurePosixPath(os.fsdecode(filename))))
    print(json.dumps(sorted(checks)))


def _checks_for(path: PurePosixPath) -> set[str]:
    parts = path.parts
    if (
        path.suffix == ".md"
        and (len(parts) == 1 or parts[0] in {"docs", "examples", "tickets"})
    ) or parts == ("LICENSE",):
        return set()
    if parts in {("pyproject.toml",), ("uv.lock",), ("release.toml",)} or parts == (
        "examples",
        "reference-service",
        "pyproject.toml",
    ):
        return _STANDARD | {"browser", "dependencies"}
    if parts[:3] == ("tests", "fixtures", "sse") and parts[3:4] in {
        ("generated",),
        ("generated_python",),
    }:
        return {"static", "types", "python", "clients"}
    if parts in {("package.json",), ("pnpm-lock.yaml",)}:
        return {"static", "types", "python", "clients", "browser"}
    if parts == ("smelt.yml",):
        return {"static"}
    if parts[:2] == ("tests", "browser"):
        return {"static", "clients", "browser"}
    if parts[:3] == ("tests", "typescript", "webrtc"):
        return {"static", "clients"}
    if parts[:2] == ("tests", "typescript"):
        # Python integration tests also execute the SSE and app SDK consumers.
        return {"static", "clients", "python"}
    if (
        parts[0] == "tests"
        and len(parts) > 2
        and parts[1] in {"unit", "integration", "contract"}
        and path.match("test_*.py")
    ):
        checks = {"static", "types", "python"}
        if parts[:4] == ("tests", "integration", "integrations", "database"):
            checks.add("postgres")
        return checks
    if parts[0] in {"fastapi_canon", "examples"}:
        if parts[:2] == ("fastapi_canon", "checks"):
            return {"static", "types", "python", "clients"}
        if parts[:2] == ("fastapi_canon", "codegen") or (
            parts[:2] == ("fastapi_canon", "integrations")
            and parts[3:4] == ("codegen",)
        ):
            return {"static", "types", "python", "clients", "browser"}
        return _STANDARD | {"browser"}
    # Shared fixtures, dependency and workflow changes, and new top-level inputs.
    return _FULL


if __name__ == "__main__":
    _main()
