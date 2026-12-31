import importlib
import io
import json
import os
import secrets
import socket
import sys
import threading
from contextlib import chdir, redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi_canon.checks.scan import retain_syntax

from .structure import main


def _serve(path: Path, root: Path, arguments: list[str]) -> None:
    identity = _identity()
    token, proof = secrets.token_hex(32), secrets.token_hex(32)
    with socket.create_server(("127.0.0.1", 0)) as server, retain_syntax():
        server.settimeout(180)
        endpoint = json.dumps(
            {"port": server.getsockname()[1], "token": token, "proof": proof}
        )
        with NamedTemporaryFile(dir=path.parent, delete=False) as pending:
            pending.write(endpoint.encode())
        descriptor = Path(pending.name)
        descriptor.replace(path)
        try:
            while True:
                try:
                    stream, _ = server.accept()
                except TimeoutError:
                    return
                with stream:
                    stream.settimeout(0.5)
                    with stream.makefile("rb") as request:
                        if not secrets.compare_digest(
                            request.readline(66), token.encode() + b"\n"
                        ):
                            continue
                    watchdog = threading.Timer(10, os._exit, args=(2,))
                    watchdog.start()
                    try:
                        if _identity() != identity:
                            return
                        stream.sendall(_check(root, arguments, proof))
                    finally:
                        watchdog.cancel()
                        watchdog.join()
        finally:
            with suppress(OSError):
                if path.read_bytes() == endpoint.encode():
                    path.unlink()


def _identity() -> dict[Path, bytes]:
    package = Path(__file__).resolve().parents[1]
    sources: dict[Path, bytes] = {}
    for folder in (package, package / "cli", package / "checks"):
        sources.update((path, path.read_bytes()) for path in folder.glob("*.py"))
    return sources


def _check(root: Path, arguments: list[str], proof: str) -> bytes:
    out, err = io.StringIO(), io.StringIO()
    with chdir(root), redirect_stdout(out), redirect_stderr(err):
        importlib.invalidate_caches()
        try:
            status = main(arguments)
        except SystemExit as exit_info:
            status = int(exit_info.code or 0)
    report = {
        "proof": proof,
        "status": status,
        "stdout": out.getvalue(),
        "stderr": err.getvalue(),
    }
    return json.dumps(report).encode() + b"\n"


if __name__ == "__main__":
    _serve(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:])
