import asyncio
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from pathlib import Path

import pytest
from dishka import Scope
from fastapi import FastAPI
from sqlalchemy import (
    Column,
    Enum,
    ForeignKey,
    Integer,
    MetaData,
    Sequence,
    String,
    Table,
    inspect,
    text,
)
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import DropSchema

from fastapi_canon import Application, Feature
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations.database import Database, SchemaCleanupError, Tables


class Schema(DeclarativeBase):
    pass


class Item(Schema):
    __tablename__ = "items"

    name: Mapped[str] = mapped_column(String(80), primary_key=True)


class Note(Schema):
    __tablename__ = "notes"

    text: Mapped[str] = mapped_column(String(80), primary_key=True)


class Conventional(DeclarativeBase):
    metadata = MetaData(naming_convention={"pk": "pk_%(table_name)s"})


class Tag(Conventional):
    __tablename__ = "tags"

    name: Mapped[str] = mapped_column(String(80), primary_key=True)


@pytest.mark.parametrize(
    ("second", "message"),
    [(Item, "'items' and 'copies'"), (Tag, "naming conventions")],
    ids=["duplicate-table", "naming-conventions"],
)
def test_conflicting_table_declarations_fail_the_composition_check(
    second: type, message: str
) -> None:
    composition = Application(
        features=[
            Feature(name="items", integrations=[Tables(Item)]),
            Feature(name="copies", integrations=[Tables(second)]),
        ],
        integrations=[Database(url="sqlite://")],
    )

    report = composition.check(FastAPI())

    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert message in report.issues[0].message


@pytest.mark.parametrize("target", ["users.id", "jobs.missing"])
def test_preflight_names_foreign_keys_missing_from_composed_tables(target: str) -> None:
    source = MetaData()
    Table("users", source, Column("id", Integer, primary_key=True))
    jobs = Table("jobs", source, Column("owner", Integer, ForeignKey(target)))
    composition = Application(
        features=[Feature(name="worker", integrations=[Tables(jobs)])],
        integrations=[Database(url="sqlite://")],
    )
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert "worker" in report.issues[0].message
    assert "jobs.owner" in report.issues[0].message
    assert target in report.issues[0].message


def test_runtime_tables_cannot_be_omitted_from_the_declared_schema() -> None:
    items = Feature(name="items", integrations=[Tables(Item)])
    notes = Feature(name="notes", integrations=[Tables(Note)])
    composition = Application(
        features=[notes],
        integrations=[Database(url="sqlite://", schema_features=[items])],
    )
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert "notes" in report.issues[0].message
    assert "schema_features" in report.issues[0].hint


async def test_selected_tables_are_fresh_for_each_test_app() -> None:
    composition = Application(
        features=[
            Feature(name="items", integrations=[Tables(Item)]),
            Feature(name="notes", integrations=[Tables(Note)]),
        ],
        integrations=[Database(url="sqlite://")],
    ).for_test(features=["notes"], integrations=[Database.for_test()])
    first = composition.build(FastAPI())
    second = composition.build(FastAPI())
    async with (
        asyncio.timeout(10),
        first.router.lifespan_context(first),
        second.router.lifespan_context(second),
    ):
        engine = await first.state.dishka_container.get(AsyncEngine)
        async with engine.begin() as connection:
            await connection.execute(text("INSERT INTO notes VALUES ('private')"))
        assert engine.url.database is not None
        path = Path(engine.url.database)
        assert await asyncio.to_thread(path.is_file)
        other = await second.state.dishka_container.get(AsyncEngine)
        async with other.connect() as connection:
            names = await connection.run_sync(
                lambda sync: inspect(sync).get_table_names()
            )
            assert names == ["notes"]
            assert await connection.scalar(text("SELECT count(*) FROM notes")) == 0
    assert not await asyncio.to_thread(path.exists)


async def test_overlapping_sqlite_requests_isolate_uncommitted_writes() -> None:
    composition = Application(
        features=[Feature(name="items", integrations=[Tables(Item)])],
        integrations=[Database.for_test()],
    )
    async with asyncio.timeout(10), composition.container() as container:
        async with container(scope=Scope.REQUEST) as writer:
            session = await writer.get(AsyncSession)
            session.add(Item(name="pending"))
            await session.flush()
            async with container(scope=Scope.REQUEST) as reader:
                concurrent = await reader.get(AsyncSession)
                assert await concurrent.get(Item, "pending") is None
        async with container(scope=Scope.REQUEST) as after_commit:
            committed = await after_commit.get(AsyncSession)
            assert await committed.get(Item, "pending") is not None


def test_test_database_refuses_persistent_sqlite(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="SQLite"):
        Database.for_test(url=f"sqlite:///{tmp_path / 'real.db'}")


def test_test_database_rejects_tables_outside_its_schema() -> None:
    shared = Table("items", MetaData(schema="public"), Column("id", Integer))
    composition = Application(
        features=[Feature(name="items", integrations=[Tables(shared)])],
        integrations=[Database.for_test()],
    )
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert "explicit schema" in report.issues[0].message


@pytest.mark.parametrize("shared", ["enum", "sequence"])
async def test_fresh_schema_reuses_existing_postgres_objects(
    postgres_database: Database, shared: str
) -> None:
    async with asyncio.timeout(15), postgres_database.open_engine() as owner:
        async with owner.begin() as connection:
            schema = await connection.scalar(text("SELECT current_schema()"))
            column: Column[str] | Column[int]
            if shared == "enum":
                await connection.execute(text("CREATE TYPE state AS ENUM ('ready')"))
                column = Column("state", Enum("ready", name="state", schema=schema))
            else:
                await connection.execute(text("CREATE SEQUENCE numbers"))
                column = Column("number", Integer, Sequence("numbers", schema=schema))
        items = Table("items", MetaData(), column)
        composition = Application(
            features=[Feature(name="items", integrations=[Tables(items)])],
            integrations=[Database.for_test(url=owner.url)],
        )
        async with composition.container() as container:
            engine = await container.get(AsyncEngine)
            async with engine.connect() as connection:
                assert await connection.scalar(text("SELECT count(*) FROM items")) == 0


@pytest.mark.parametrize("fail_startup", [False, True])
async def test_postgres_test_schema_is_removed_on_exit(
    postgres_database: Database,
    fail_startup: bool,
) -> None:
    schemas: list[str] = []

    @asynccontextmanager
    async def use_schema(app: FastAPI) -> AsyncGenerator[None]:
        engine = await app.state.dishka_container.get(AsyncEngine)
        async with engine.begin() as connection:
            schemas.append(await connection.scalar(text("SELECT current_schema()")))
            await connection.execute(text("INSERT INTO items VALUES ('temporary')"))
        if fail_startup:
            raise RuntimeError("feature startup failed")
        yield

    async with asyncio.timeout(15), postgres_database.open_engine() as observer:
        feature = Feature(
            name="items",
            integrations=[Tables(Item)],
            lifespan=use_schema,
        )
        app = Application(
            features=[feature],
            integrations=[Database.for_test(url=observer.url)],
        ).build(FastAPI())
        with (
            pytest.raises(RuntimeError, match="feature startup failed")
            if fail_startup
            else nullcontext()
        ):
            async with app.router.lifespan_context(app):
                assert len(schemas) == 1
        assert schemas[0].startswith("canon_test_")
        async with observer.connect() as connection:
            assert await connection.scalar(
                text("SELECT to_regnamespace(:name) IS NULL"), {"name": schemas[0]}
            )


async def test_postgres_teardown_reports_a_blocked_schema_drop(
    postgres_database: Database,
) -> None:
    async with (
        asyncio.timeout(15),
        postgres_database.open_engine() as observer,
        AsyncExitStack() as locks,
    ):
        database = Database.for_test(url=observer.url)
        with pytest.raises(SchemaCleanupError, match="Timed out dropping") as caught:
            async with database.open_engine() as engine:
                async with engine.begin() as connection:
                    schema = await connection.scalar(text("SELECT current_schema()"))
                    assert isinstance(schema, str) and schema.startswith("canon_test_")
                    await connection.execute(text("CREATE TABLE held (id int)"))
                await locks.enter_async_context(_hold_table_lock(observer, schema))
        assert schema in str(caught.value)


@asynccontextmanager
async def _hold_table_lock(observer: AsyncEngine, schema: str) -> AsyncGenerator[None]:
    try:
        async with observer.begin() as blocker:
            await blocker.execute(text(f'SELECT * FROM "{schema}".held'))
            yield
    finally:
        async with observer.begin() as connection:
            await connection.execute(DropSchema(schema, cascade=True, if_exists=True))
