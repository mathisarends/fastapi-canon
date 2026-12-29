import argparse
import asyncio
import cProfile
import io
import json
import platform
import pstats
import statistics
import sys
import time
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from fastapi_canon import Composition, Feature, Router, WebSocket, public
from fastapi_canon.testing import InMemorySocketFactory
from fastapi_canon.websockets.testing import InMemoryClientSocket


class Echo(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_alias=True,
        validate_by_name=True,
        serialize_by_alias=True,
        extra="forbid",
    )
    value: int
    text: str


class PlainEcho(BaseModel):
    value: int
    text: str


class _RequestResult(BaseModel):
    method: str
    text_bytes: int
    requests: int
    sequential_round_trip_us: float
    pipelined_requests_per_s: int


class _Report(BaseModel):
    python: str
    platform: str
    scope: str
    window: int
    repeat: int
    results: list[_RequestResult]


def _application() -> FastAPI:
    bench = Router(requires=public, namespace="bench")

    @bench.ws.method()
    async def echo(params: Echo) -> Echo:
        return params

    @bench.ws.method()
    async def plain(params: PlainEcho) -> PlainEcho:
        return params

    @bench.ws.method()
    async def items(params: Echo) -> list[Echo]:
        return [params] * 10

    composition = Composition(
        websocket=WebSocket(requires=public),
        features=[Feature(name="bench", routers=[bench])],
    )
    return composition.build(FastAPI())


app = _application()


def _frame(request_id: int, method: str, length: int) -> str:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": {"value": request_id, "text": "x" * length},
        }
    )


def _main() -> None:
    parser = argparse.ArgumentParser(description="Measure WebSocket request throughput")
    parser.add_argument("--requests", type=int, default=5_000)
    parser.add_argument("--window", type=int, default=64)
    parser.add_argument("--repeat", type=int, default=5, help="median of N runs")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--profile", action="store_true", help="print the top cProfile entries"
    )
    args = parser.parse_args()
    if min(args.requests, args.window, args.repeat) < 1:
        parser.error("--requests, --window and --repeat must be positive")
    if args.profile:
        profiler = cProfile.Profile()
        profiler.enable()
        asyncio.run(_pipelined("bench.echo", args.requests, 16, window=args.window))
        profiler.disable()
        stream = io.StringIO()
        pstats.Stats(profiler, stream=stream).sort_stats("tottime").print_stats(25)
        print(stream.getvalue())
        return
    report = asyncio.run(_run(args))
    encoded = report.model_dump_json(indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")


async def _pipelined(method: str, count: int, length: int, *, window: int) -> float:
    factory, socket = await _connection()
    frames = [_frame(index, method, length) for index in range(count)]
    try:
        started = time.perf_counter()
        sent = received = 0
        while received < count:
            while sent < count and sent - received < window:
                await socket.send(frames[sent])
                sent += 1
            await socket.recv()
            received += 1
        elapsed = time.perf_counter() - started
    finally:
        await factory.close()
    return count / elapsed


async def _run(args: argparse.Namespace) -> _Report:
    results: list[_RequestResult] = []
    for method in ("bench.echo", "bench.plain", "bench.items"):
        for length in (16, 16_384):
            count = args.requests if length < 1024 else max(200, args.requests // 10)
            await _sequential(method, min(count, 200), length)
            round_trip_samples = [
                await _sequential(method, count, length) for _ in range(args.repeat)
            ]
            round_trip = round(statistics.median(round_trip_samples), 2)
            throughput_samples = [
                await _pipelined(method, count, length, window=args.window)
                for _ in range(args.repeat)
            ]
            throughput = round(statistics.median(throughput_samples))
            results.append(
                _RequestResult(
                    method=method,
                    text_bytes=length,
                    requests=count,
                    sequential_round_trip_us=round_trip,
                    pipelined_requests_per_s=throughput,
                )
            )
    return _Report(
        python=sys.version,
        platform=platform.platform(),
        scope=(
            "In-process ASGI application over InMemorySocket: frame decode, "
            "envelope and params validation, dispatch, result serialization and "
            "queueing. Excludes network, ASGI server and WebSocket framing."
        ),
        window=args.window,
        repeat=args.repeat,
        results=results,
    )


async def _sequential(method: str, count: int, length: int) -> float:
    factory, socket = await _connection()
    frames = [_frame(index, method, length) for index in range(count)]
    samples = []
    try:
        for frame in frames:
            started = time.perf_counter()
            await socket.send(frame)
            await socket.recv()
            samples.append(time.perf_counter() - started)
    finally:
        await factory.close()
    return statistics.median(samples) * 1e6


async def _connection() -> tuple[InMemorySocketFactory, InMemoryClientSocket]:
    factory = InMemorySocketFactory(app)
    return factory, await factory("ws://bench/ws")


if __name__ == "__main__":
    _main()
