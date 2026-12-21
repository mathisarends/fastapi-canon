import argparse
import asyncio
import gc
import hashlib
import json
import os
import statistics
import tempfile
from pathlib import Path
from time import perf_counter

from fastapi import FastAPI
from fastapi_canon import APIRouter, Composition, Error, Feature
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations
from fastapi_canon.integrations.database import AlembicMigrations, Database
from pydantic import BaseModel
from sqlalchemy import Column, Integer, MetaData, String, Table, event
from sqlalchemy.ext.asyncio import AsyncEngine


class _Item(BaseModel):
    name: str
    id: int
    tags: list[str]


async def _read_item(item_id: int, limit: int = 5) -> _Item:
    return _Item(name="example", id=item_id, tags=[])


def _main() -> None:
    parser = argparse.ArgumentParser(
        description="Measure medians after one warm-up. Use zero to skip a scenario."
    )
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--routes", type=int, default=100)
    parser.add_argument("--tables", type=int, default=25)
    parser.add_argument(
        "--postgres", action="store_true", help="Use CANON_TEST_POSTGRES_URL"
    )
    args = parser.parse_args()
    if args.rounds < 1 or min(args.routes, args.tables) < 0:
        parser.error("Use positive rounds and nonnegative route and table counts")
    if args.routes:
        _build(args.routes, args.rounds)
    if args.tables:
        url = os.environ["CANON_TEST_POSTGRES_URL"] if args.postgres else "sqlite://"
        asyncio.run(_database(url, args.tables, args.rounds))


def _build(routes: int, rounds: int) -> None:
    composition = _application(routes)
    samples = []
    fingerprints = set()
    for _ in range(rounds + 1):
        gc.collect()
        started = perf_counter()
        app = composition.build(FastAPI(title="Measured"))
        samples.append(perf_counter() - started)
        document = app.openapi()
        if len(document["paths"]) != routes:
            raise RuntimeError("The schema does not contain every route")
        payload = json.dumps(document, sort_keys=True).encode()
        fingerprints.add(hashlib.sha256(payload).hexdigest())
    if len(fingerprints) != 1:
        raise RuntimeError("OpenAPI changed between rounds")
    print(f"{routes} routes, OpenAPI SHA-256 {fingerprints.pop()}")
    _report("Composition.build", samples)


def _application(routes: int) -> Composition:
    features = []
    for start in range(0, routes, 10):
        router = APIRouter()
        missing: Error[Exception] = Error(
            error=type(f"Missing{start}", (Exception,), {}),
            status=404,
            code=f"missing_{start}",
            title="Not found",
        )
        for index in range(start, min(start + 10, routes)):
            router.get(
                f"/items{index}/{{item_id}}",
                operation_id=f"read_item_{index}",
                raises=[missing],
            )(_read_item)
        features.append(
            Feature(name=f"items{start}", routers=[router], errors=[missing])
        )
    return Composition(features=features, prefix="/api/v1")


async def _database(url: str, tables: int, rounds: int) -> None:
    metadata = MetaData()
    for index in range(tables):
        Table(
            f"item_{index}",
            metadata,
            Column("id", Integer, primary_key=True),
            Column("name", String(80), nullable=False, index=True),
        )
    feature = Feature(
        name="items",
        integrations=FeatureIntegrations(tables=[*metadata.tables.values()]),
    )
    base = Composition(features=[feature])
    composition = base.for_test(
        features=["items"],
        integrations=AppIntegrations(database=Database.for_test(url=url)),
    )
    samples = []
    for _ in range(rounds + 1):
        gc.collect()
        app = composition.build(FastAPI())
        async with app.router.lifespan_context(app):
            started = perf_counter()
            engine = await app.state.dishka_container.get(AsyncEngine)
            samples.append(perf_counter() - started)
    print(f"{tables} tables on {engine.dialect.name}")
    _report("First test engine with schema", samples)
    with tempfile.TemporaryDirectory() as directory:
        migrations = AlembicMigrations(directory=Path(directory), metadata=metadata)
        migrations.initialize()
        async with Database.for_test(url=url).open_engine() as engine:
            async with engine.begin() as connection:
                await connection.run_sync(metadata.create_all, checkfirst=False)
            await migrations.revision(engine, message="baseline")
            await migrations.upgrade(engine)
            await _check_schema(migrations, engine, rounds)


async def _check_schema(
    migrations: AlembicMigrations, engine: AsyncEngine, rounds: int
) -> None:
    statements = 0

    def count(*args: object) -> None:
        nonlocal statements
        statements += 1

    event.listen(engine.sync_engine, "before_cursor_execute", count)
    samples = []
    for _ in range(rounds + 1):
        statements = 0
        started = perf_counter()
        await migrations.require_current(engine)
        samples.append(perf_counter() - started)
    _report(f"require_current ({statements} SQL statements)", samples)


def _report(name: str, samples: list[float]) -> None:
    print(f"{name}: {statistics.median(samples[1:]) * 1000:.2f} ms", flush=True)


if __name__ == "__main__":
    _main()
