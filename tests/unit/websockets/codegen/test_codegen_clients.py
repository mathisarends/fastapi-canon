import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from fastapi_canon.cli import main


@pytest.mark.parametrize(
    "name", ["generated_clients", "socket_protocol", "typed_socket"]
)
def test_clients_match_the_live_contract(socket_clients: Path, name: str) -> None:
    config = socket_clients / name / "fastapi-canon.toml"
    assert main(["generate", "--config", str(config), "--check"]) == 0


def test_generated_clients_pass_strict_mypy(socket_clients: Path) -> None:
    roots = [str(path) for path in socket_clients.glob("*/python")]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--config-file",
            Path(__file__).resolve().parents[4] / "pyproject.toml",
            "--strict",
            "--explicit-package-bases",
            *roots,
        ],
        cwd=socket_clients,
        env={**os.environ, "MYPYPATH": os.pathsep.join(roots)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_generated_clients_pass_ty(socket_clients: Path) -> None:
    roots = sorted(socket_clients.glob("*/python"))
    sources = [path for root in roots for path in root.rglob("*.py")]
    assert sources
    imports = [arg for root in roots for arg in ("--extra-search-path", root)]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ty",
            "check",
            "--python",
            sys.executable,
            *imports,
            *sources,
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_typescript_automation_client_compiles(socket_clients: Path) -> None:
    node = shutil.which("node")
    compiler = Path(__file__).parents[4] / "node_modules/typescript/bin/tsc"
    if not node or not compiler.is_file():
        pytest.skip("Install Node and the root pnpm dependencies to compile the SDK")
    result = subprocess.run(
        [
            node,
            compiler,
            "--noEmit",
            "-p",
            socket_clients / "generated_clients/typescript",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
