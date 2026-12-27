import argparse
import compileall
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _main() -> None:
    parser = argparse.ArgumentParser(
        description="Check both SDKs for a consumer contract"
    )
    parser.add_argument("schema", type=Path)
    args = parser.parse_args()
    document = json.loads(args.schema.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="canon-websocket-consumer-") as temporary:
        working = Path(temporary)
        python = working / "consumer_client"
        (working / "contracts").mkdir()
        shutil.copyfile(args.schema, working / "contracts/openrpc.json")
        (working / "fastapi-canon.toml").write_text(
            """[codegen]
version = 2
[codegen.targets.python]
transports = ["websocket"]
language = "python"
output = "."
package = "consumer_client"
[codegen.targets.typescript]
transports = ["websocket"]
language = "typescript"
output = "typescript"
""",
            encoding="utf-8",
        )
        command = [sys.executable, "-I", "-m", "fastapi_canon", "generate"]
        subprocess.run(command, cwd=working, check=True, timeout=30)
        subprocess.run([*command, "--check"], cwd=working, check=True, timeout=30)
        assert compileall.compile_dir(python, quiet=1)
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); import consumer_client",
                str(working),
            ],
            check=True,
            cwd=working,
        )
        ruff = shutil.which("ruff")
        assert ruff, "Install Ruff in the consumer-check environment"
        isolated = ("--isolated", "--target-version", "py312")
        subprocess.run(
            [
                ruff,
                "check",
                *isolated,
                "--select",
                "E,F,I,UP,B,BLE,SIM,PGH003,RUF",
                str(python),
            ],
            check=True,
            cwd=working,
        )
        subprocess.run(
            [ruff, "format", *isolated, "--check", str(python)],
            check=True,
            cwd=working,
        )
        node = shutil.which("node")
        compiler = _ROOT / "node_modules/typescript/bin/tsc"
        assert node and compiler.is_file(), (
            "Run pnpm install --frozen-lockfile --ignore-scripts first"
        )
        subprocess.run(
            [
                node,
                str(compiler),
                "--strict",
                "--target",
                "ES2022",
                "--rewriteRelativeImportExtensions",
                "--module",
                "ESNext",
                "--moduleResolution",
                "Bundler",
                "--lib",
                "ES2022,DOM,DOM.Iterable,ESNext.Disposable",
                "--skipLibCheck",
                "--noEmit",
                "typescript/src/index.ts",
            ],
            cwd=working,
            check=True,
        )
    print(
        f"Both SDKs passed generation, drift and compilation: {args.schema} "
        f"({len(document['methods'])} methods)",
        flush=True,
    )


if __name__ == "__main__":
    _main()
