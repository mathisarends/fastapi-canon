import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest


async def run_typescript_example(example: Path, destination: Path, source: str) -> str:
    node = shutil.which("node")
    tsc = Path(__file__).parents[3] / "node_modules/typescript/bin/tsc"
    if not node or not tsc.is_file():
        pytest.skip("Install the pinned TypeScript dependencies to compile the SDK")
    shutil.copytree(example / "typescript", destination, dirs_exist_ok=True)
    (destination / "consumer.ts").write_text(source, encoding="utf-8")

    async def run(*args: str) -> str:
        result = await asyncio.to_thread(
            subprocess.run,
            [node, *args],
            cwd=destination,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.strip()

    await run(str(tsc), "-p", ".")
    await run(
        str(tsc),
        "--ignoreConfig",
        "--strict",
        "--target",
        "ES2022",
        "--module",
        "NodeNext",
        "--lib",
        "ES2022,DOM,DOM.Iterable,ESNext.Disposable",
        "consumer.ts",
    )
    return await run("consumer.js")
