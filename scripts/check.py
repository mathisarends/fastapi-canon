from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from time import perf_counter

_ROOT = Path(__file__).resolve().parents[1]
_REFERENCE = _ROOT / "examples/reference-service"
_TRANSPORTS = ("sse", "websockets")


def _main() -> None:
    parser = argparse.ArgumentParser(description="Run Canon quality gates")
    parser.add_argument(
        "gate",
        choices=("all", "architecture", "lint", "types", "test", "clients"),
    )
    parser.add_argument("--report-dir", type=Path)
    parser.add_argument(
        "--parallel-tests",
        action="store_true",
        help="Run the root suite on four pytest workers",
    )
    args = parser.parse_args()
    runner = _RunCheck(args.report_dir)
    gates = (
        ("architecture", "lint", "types", "test", "clients")
        if args.gate == "all"
        else (args.gate,)
    )
    for gate in gates:
        runner.gate = gate
        if gate == "architecture":
            runner(
                _ROOT,
                "uv",
                "run",
                "--frozen",
                "smelt",
                "check",
                "--config",
                "smelt.yml",
                "--fail-on",
                "warning",
                python=False,
            )
        elif gate == "lint":
            runner(_ROOT, "scripts/check_documentation.py")
            # Moving configs can leave stale import classifications in Ruff's cache.
            runner(_ROOT, "-m", "ruff", "check", "--no-cache", ".")
            runner(_ROOT, "-m", "ruff", "format", "--no-cache", "--check", ".")
            for transport in _TRANSPORTS:
                source = f"fastapi_canon/integrations/{transport}"
                config = (
                    "--config",
                    f"fastapi_canon/integrations/{transport}/.ruff.toml",
                )
                runner(_ROOT, "-m", "ruff", "check", "--no-cache", *config, source)
                runner(
                    _ROOT,
                    "-m",
                    "ruff",
                    "format",
                    "--no-cache",
                    "--check",
                    *config,
                    source,
                )
        elif gate == "types":
            # The runnable consumer imports generated, ignored example clients.
            # Materialize them from saved contracts without rewriting those inputs,
            # then verify live drift before checking the consumer's types.
            example = "examples/canonical_errors/fastapi-canon.toml"
            runner(
                _ROOT,
                "-m",
                "fastapi_canon",
                "generate",
                "--config",
                example,
                "--offline",
            )
            runner(
                _ROOT, "-m", "fastapi_canon", "generate", "--config", example, "--check"
            )
            runner(_ROOT, "-m", "mypy")
            runner(
                _ROOT,
                "-m",
                "pyright",
                "--project",
                "pyproject.toml",
                "--pythonpath",
                sys.executable,
            )
            runner(
                _ROOT,
                "-m",
                "pylint",
                "--rcfile",
                "pyproject.toml",
                "fastapi_canon/integrations/sse",
            )
            runner(_ROOT, "uv", "build", "--out-dir", "dist/typecheck", python=False)
            metadata = tomllib.loads((_ROOT / "pyproject.toml").read_text("utf-8"))
            version = metadata["project"]["version"]
            (wheel,) = (_ROOT / "dist/typecheck").glob(f"fastapi_canon-{version}-*.whl")
            runner(
                _ROOT / "dist/typecheck",
                "uv",
                "run",
                "--isolated",
                "--no-project",
                "--no-cache",
                "--python",
                sys.executable,
                "--with",
                str(wheel) + "[codegen,websockets,otel]",
                "--with",
                "pyright==1.1.414",
                "python",
                str(_ROOT / "scripts/websockets/verify_types.py"),
                python=False,
            )
            runner(_REFERENCE, "-m", "mypy", "src", "tests")
        elif gate == "test":
            reports = (
                ("--junitxml", str(runner.directory / "python.xml"))
                if runner.directory
                else ()
            )
            runner(
                _ROOT,
                "-m",
                "pytest",
                "-q",
                *(("-n", "4", "--dist", "loadfile") if args.parallel_tests else ()),
                "--durations=30",
                *reports,
            )
            reference_reports = (
                ("--junitxml", str(runner.directory / "reference.xml"))
                if runner.directory
                else ()
            )
            runner(_REFERENCE, "-m", "pytest", "-q", *reference_reports)
        elif gate == "clients":
            for name in ("generated_clients", "socket_protocol", "typed_socket"):
                runner(
                    _ROOT,
                    "-m",
                    "fastapi_canon.integrations.websockets.codegen.cli",
                    "generate",
                    "--config",
                    f"examples/websockets/{name}/rpcgen.toml",
                    "--check",
                )
            runner(_ROOT, "scripts/sse/codegen.py", "--check")
            # Paths and options live in [tool.ty]; the dev group pins ty.
            runner(_ROOT, "-m", "ty", "check", "--python", sys.executable)
            for task in ("typecheck", "test:coverage"):
                runner(_ROOT, _pnpm(), "run", task, python=False)


def _pnpm() -> str:
    pnpm = shutil.which("pnpm.cmd") or shutil.which("pnpm")
    if pnpm is None:
        raise SystemExit(
            "pnpm is required for TypeScript client checks; see docs/90-contributing.md"
        )
    return pnpm


class _RunCheck:
    def __init__(self, directory: Path | None) -> None:
        self.directory = directory.resolve() if directory else None
        self.gate = ""
        self._commands: list[dict[str, object]] = []
        if self.directory:
            self.directory.mkdir(parents=True, exist_ok=True)

    def __call__(self, root: Path, *arguments: str, python: bool = True) -> None:
        command = [sys.executable, *arguments] if python else list(arguments)
        print(f"[{root.relative_to(_ROOT)}] {' '.join(command)}", flush=True)
        started = perf_counter()
        completed = subprocess.run(command, cwd=root, check=False)
        elapsed = perf_counter() - started
        print(f"[{self.gate}] {elapsed:.2f}s; exit {completed.returncode}", flush=True)
        self._commands.append(
            {
                "gate": self.gate,
                "cwd": str(root.relative_to(_ROOT)),
                "command": command,
                "seconds": elapsed,
                "returncode": completed.returncode,
            }
        )
        if self.directory:
            (self.directory / f"{self.gate}.json").write_text(
                json.dumps(
                    {
                        "python": sys.version,
                        "platform": sys.platform,
                        "commands": [
                            item for item in self._commands if item["gate"] == self.gate
                        ],
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        completed.check_returncode()


if __name__ == "__main__":
    _main()
