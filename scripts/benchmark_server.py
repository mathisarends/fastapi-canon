import sys
from time import perf_counter, process_time


def _main() -> None:
    import argparse
    import os
    import statistics
    import subprocess
    import tempfile
    from pathlib import Path
    from typing import NamedTuple

    from fastapi_canon.integrations.database.cli import main as database_cli

    class Sample(NamedTuple):
        elapsed: float
        cpu: float

    parser = argparse.ArgumentParser(
        description="Time fresh Uvicorn processes until the first HTTP 200 on /health."
    )
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("Use a positive number of rounds")
    cases = ("fastapi", "canon", "reference")
    samples: dict[str, list[Sample]] = {name: [] for name in cases}
    with tempfile.TemporaryDirectory() as directory:
        database = Path(directory) / "reference.db"
        os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{database.as_posix()}"
        if database_cli(["--database", "app.main:app", "upgrade", "head"]):
            raise RuntimeError("Could not migrate the temporary reference database")
        for index in range(args.rounds):
            for name in cases if index % 2 == 0 else reversed(cases):
                result = subprocess.check_output(
                    [sys.executable, __file__, "--worker", name, str(perf_counter())],
                    text=True,
                    timeout=90,
                )
                elapsed, cpu = map(float, result.split())
                samples[name].append(Sample(elapsed, cpu))

    print(f"Python {sys.version.split()[0]}, {args.rounds} fresh processes per case")
    print("               median       min       max    median CPU")
    for name, rows in samples.items():
        times, usage = zip(*rows, strict=True)
        print(
            f"{name:12} {statistics.median(times):7.0f} ms"
            f" {min(times):6.0f} ms {max(times):6.0f} ms"
            f" {statistics.median(usage):9.0f} ms"
        )


def _worker(name: str, started: float) -> None:
    import asyncio

    import uvicorn
    from fastapi import FastAPI

    class Probe(uvicorn.Server):
        async def main_loop(self) -> None:
            port = self.servers[0].sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                writer.write(
                    b"GET /health HTTP/1.1\r\nHost: localhost\r\n"
                    b"Connection: close\r\n\r\n"
                )
                await writer.drain()
                response = await reader.read()
                if not response.startswith(b"HTTP/1.1 200 ") or b'"ok"' not in response:
                    raise RuntimeError(f"Unexpected health response: {response!r}")
                print((perf_counter() - started) * 1000, process_time() * 1000)
            finally:
                writer.close()
                await writer.wait_closed()

    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app: FastAPI | str
    if name == "reference":
        app = "app.main:app"
    elif name == "canon":
        from fastapi_canon import APIRouter, Composition, Feature

        router = APIRouter()
        router.get("/health")(health)
        composition = Composition(features=[Feature(name="system", routers=[router])])
        app = composition.build(FastAPI())
    else:
        app = FastAPI()
        app.get("/health")(health)
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, lifespan="on", log_level="error"
    )
    server = Probe(config)
    server.run()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        _worker(sys.argv[2], float(sys.argv[3]))
    else:
        _main()
