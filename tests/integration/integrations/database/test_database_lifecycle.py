import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import (
    AbstractContextManager,
    asynccontextmanager,
    contextmanager,
    nullcontext,
)
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy import Column, MetaData, String, Table, event, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

from fastapi_canon import Application, Feature
from fastapi_canon.integrations.database import Database, Tables


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        ("success", ["enter", "query", "exit", "dispose"]),
        ("operation", ["enter", "query", "exit", "dispose"]),
        ("cancel", ["enter", "query", "exit", "dispose"]),
        ("entry", ["enter", "exit", "dispose"]),
        ("factory", ["dispose"]),
        ("cleanup", ["enter", "query", "exit", "dispose"]),
    ],
)
async def test_engine_context_exits_before_disposal_even_on_failure(  # noqa: C901 -- one scenario with shared setup
    outcome: str, expected: list[str]
) -> None:
    calls: list[str] = []
    observed_errors: list[type[BaseException]] = []

    def query(*args: object) -> None:
        if args[2] == "SELECT 1":
            calls.append("query")

    @contextmanager
    def context(engine: AsyncEngine) -> Iterator[None]:
        calls.append("enter")
        event.listen(engine.sync_engine, "before_cursor_execute", query)
        try:
            if outcome == "entry":
                raise RuntimeError("entry failed")
            yield
        except BaseException as error:
            observed_errors.append(type(error))
            raise
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", query)
            calls.append("exit")
        if outcome == "cleanup":
            raise RuntimeError("cleanup failed")

    def factory(engine: AsyncEngine) -> AbstractContextManager[None]:
        def disposed(sync_engine: object) -> None:
            calls.append("dispose")

        event.listen(engine.sync_engine, "engine_disposed", disposed)
        if outcome == "factory":
            raise RuntimeError("factory failed")
        return context(engine)

    database = Database(url="sqlite://", engine_context=factory)
    expected_error = (
        pytest.raises(asyncio.CancelledError)
        if outcome == "cancel"
        else pytest.raises(RuntimeError, match="failed")
        if outcome != "success"
        else nullcontext()
    )
    async with asyncio.timeout(10):
        with expected_error:
            async with database.open_engine() as engine, engine.connect() as connection:
                assert await connection.scalar(text("SELECT 1")) == 1
                if outcome == "operation":
                    raise RuntimeError("operation failed")
                if outcome == "cancel":
                    raise asyncio.CancelledError
    assert calls == expected
    assert observed_errors == (
        [asyncio.CancelledError]
        if outcome == "cancel"
        else [RuntimeError]
        if outcome in {"operation", "entry"}
        else []
    )


@pytest.mark.parametrize("fail_startup", [False, True])
async def test_context_is_per_app_and_outlives_feature_cleanup(
    fail_startup: bool,
) -> None:
    calls: list[str] = []
    engines: list[AsyncEngine] = []

    @contextmanager
    def context(engine: AsyncEngine) -> Iterator[None]:
        engines.append(engine)
        calls.append("enter")
        try:
            yield
        finally:
            calls.append("exit")

    database = Database(url="sqlite://", engine_context=context)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = await app.state.dishka_container.get(AsyncEngine)
        try:
            if fail_startup:
                raise RuntimeError("feature startup failed")
            yield
        finally:
            async with engine.connect() as connection:
                assert await connection.scalar(text("SELECT 1")) == 1
            calls.append("feature-exit")

    feature = Feature(name="consumer", lifespan=lifespan)
    first = Application(features=[feature], integrations=[database]).build(FastAPI())
    second = Application(features=[feature], integrations=[database]).build(FastAPI())
    assert calls == []
    async with asyncio.timeout(10):
        with (
            pytest.raises(RuntimeError, match="feature startup failed")
            if fail_startup
            else nullcontext()
        ):
            async with first.router.lifespan_context(first):
                assert calls == ["enter"]
        with (
            pytest.raises(RuntimeError, match="feature startup failed")
            if fail_startup
            else nullcontext()
        ):
            async with second.router.lifespan_context(second):
                assert calls == ["enter", "feature-exit", "exit", "enter"]
    assert len(engines) == 2
    assert engines[0] is not engines[1]
    assert calls == ["enter", "feature-exit", "exit"] * 2


async def test_declaring_tables_keeps_the_engine_lazy_and_creates_no_schema(
    tmp_path: Path,
) -> None:
    filename = tmp_path / "lazy.db"
    items = Table("items", MetaData(), Column("name", String, primary_key=True))
    calls: list[str] = []

    @contextmanager
    def context(engine: AsyncEngine) -> Iterator[None]:
        calls.append("enter")
        try:
            yield
        finally:
            calls.append("exit")

    app = Application(
        features=[Feature(name="catalog", integrations=[Tables(items)])],
        integrations=[Database(url=f"sqlite:///{filename}", engine_context=context)],
    ).build(FastAPI())
    async with asyncio.timeout(15), app.router.lifespan_context(app):
        assert calls == []
        assert not filename.exists()
        engine = await app.state.dishka_container.get(AsyncEngine)
        assert calls == ["enter"]
        assert not filename.exists()
        async with engine.connect() as connection:
            assert (
                await connection.run_sync(lambda sync: inspect(sync).get_table_names())
                == []
            )
    assert calls == ["enter", "exit"]
    assert filename.is_file()
