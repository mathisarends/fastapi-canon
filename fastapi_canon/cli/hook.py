import gc
import importlib
import io
import json
import os
import secrets
import socket
import sys
import sysconfig
import threading
from collections.abc import Iterator
from contextlib import chdir, redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from time import monotonic

from fastapi_canon.checks.scan import read_files_once, retain_syntax

from .main import main

_IDLE_SECONDS = 30 * 60
_CHECK_SECONDS = 60


def _serve(path: Path, root: Path, arguments: list[str]) -> None:
    token, proof = secrets.token_hex(32), secrets.token_hex(32)
    identity = _identity()
    with socket.create_server(("127.0.0.1", 0)) as server, retain_syntax():
        endpoint = json.dumps(
            {"port": server.getsockname()[1], "token": token, "proof": proof}
        )
        _publish(path, endpoint)
        try:
            for stream in _connections(server, path, endpoint):
                stream.settimeout(0.5)
                with stream.makefile("rb") as request:
                    if not secrets.compare_digest(
                        request.readline(66), token.encode() + b"\n"
                    ):
                        continue
                watchdog = threading.Timer(_CHECK_SECONDS, os._exit, args=(2,))
                watchdog.start()
                try:
                    if _identity() != identity:
                        return
                    stream.sendall(_check(root, arguments, proof))
                finally:
                    watchdog.cancel()
                    watchdog.join()
        finally:
            gc.enable()
            with suppress(OSError):
                if path.read_bytes() == endpoint.encode():
                    path.unlink()


def _connections(
    server: socket.socket, path: Path, endpoint: str
) -> Iterator[socket.socket]:
    deadline = monotonic() + _IDLE_SECONDS
    gc.disable()
    collected = False
    while (remaining := deadline - monotonic()) > 0:
        server.settimeout(min(remaining, 60 if collected else 0.25))
        try:
            stream, _ = server.accept()
        except TimeoutError:
            if not collected:
                gc.collect()
                collected = True
            if not path.is_file() or path.read_bytes() != endpoint.encode():
                return
            continue
        with stream:
            yield stream
        collected = False
        deadline = monotonic() + _IDLE_SECONDS


def _publish(path: Path, endpoint: str) -> None:
    pending = path.with_suffix(f".{os.getpid()}.pending")
    descriptor = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(endpoint.encode())
    pending.replace(path)


def _identity() -> dict[Path, bytes]:
    package = Path(__file__).resolve().parents[1]
    sources: dict[Path, bytes] = {}
    for folder in (package, package / "cli", package / "checks"):
        sources.update((path, path.read_bytes()) for path in folder.glob("*.py"))
    for scheme in ("purelib", "platlib"):
        installed = Path(sysconfig.get_path(scheme))
        sources[installed] = str(installed.stat().st_mtime_ns).encode()
    return sources


def _check(root: Path, arguments: list[str], proof: str) -> bytes:
    out, err = io.StringIO(), io.StringIO()
    with chdir(root), redirect_stdout(out), redirect_stderr(err), read_files_once():
        importlib.invalidate_caches()
        try:
            status = main(["check", "--static", *arguments])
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
