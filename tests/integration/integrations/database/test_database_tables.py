import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    inspect,
    text,
)
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from fastapi_canon import Composition, Feature
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.database import AlembicMigrations, Database, Tables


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


async def test_startup_requires_the_tables_of_every_installed_feature(
    tmp_path: Path,
) -> None:
    url = f"sqlite:///{tmp_path / 'tables.db'}"
    items_only = MetaData()
    Schema.metadata.tables["items"].to_metadata(items_only)
    applied = AlembicMigrations(directory=tmp_path / "migrations", metadata=items_only)
    applied.initialize()
    async with asyncio.timeout(20), Database(url=url).open_engine() as engine:
        await applied.revision(engine, message="items", autogenerate=True)
        await applied.upgrade(engine)
    database = Database(
        url=url, migrations=AlembicMigrations(directory=tmp_path / "migrations")
    )
    engines: list[AsyncEngine] = []

    @asynccontextmanager
    async def use_engine(app: FastAPI) -> AsyncGenerator[None]:
        engines.append(await app.state.dishka_container.get(AsyncEngine))
        yield

    items = Feature(name="items", integrations=[Tables(Item)])
    notes = Feature(
        name="notes", lifespan=use_engine, integrations=[Tables(Note.__table__)]
    )

    ready = Composition(features=[items], integrations=[database]).build(FastAPI())
    async with asyncio.timeout(10), ready.router.lifespan_context(ready):
        assert ready.state.dishka_container is not None
    incomplete = Composition(features=[items, notes], integrations=[database]).build(
        FastAPI()
    )
    async with asyncio.timeout(10):
        with pytest.raises(RuntimeError, match="schema is incomplete"):
            async with incomplete.router.lifespan_context(incomplete):
                pytest.fail("Startup must require the notes table")
    assert engines == []


@pytest.mark.parametrize(
    ("metadata", "second", "message"),
    [
        (None, Tables(Item), "'items' and 'copies'"),
        (Schema.metadata, Tables(Note), "declares metadata="),
        (None, Tables(Tag), "naming conventions"),
    ],
    ids=["duplicate-table", "explicit-metadata", "naming-conventions"],
)
def test_conflicting_table_declarations_fail_the_composition_check(
    tmp_path: Path, metadata: MetaData | None, second: Tables, message: str
) -> None:
    database = Database(
        url="sqlite://",
        migrations=AlembicMigrations(directory=tmp_path, metadata=metadata),
    )
    composition = Composition(
        features=[
            Feature(name="items", integrations=[Tables(Item)]),
            Feature(name="copies", integrations=[second]),
        ],
        integrations=[database],
    )

    report = composition.check(FastAPI())

    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert message in report.issues[0].message


def test_tables_accept_only_mapped_classes_and_tables() -> None:
    with pytest.raises(FeatureConfigurationError, match="mapped classes or Table"):
        Tables(Schema)


def test_ownership_is_checked_without_migrations() -> None:
    composition = Composition(
        features=[
            Feature(name="items", integrations=[Tables(Item)]),
            Feature(name="copies", integrations=[Tables(Item)]),
        ],
        integrations=[Database(url="sqlite://")],
    )
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert "'items' and 'copies'" in report.issues[0].message


@pytest.mark.parametrize("target", ["users.id", "jobs.missing"])
def test_preflight_names_foreign_keys_missing_from_composed_tables(target: str) -> None:
    source = MetaData()
    Table("users", source, Column("id", Integer, primary_key=True))
    jobs = Table("jobs", source, Column("owner", Integer, ForeignKey(target)))
    composition = Composition(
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
    composition = Composition(
        features=[notes],
        integrations=[Database(url="sqlite://", schema_features=[items])],
    )
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert "notes" in report.issues[0].message
    assert "schema_features" in report.issues[0].hint


async def test_selected_tables_are_fresh_for_each_test_app() -> None:
    composition = Composition(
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
        other = await second.state.dishka_container.get(AsyncEngine)
        async with other.connect() as connection:
            names = await connection.run_sync(
                lambda sync: inspect(sync).get_table_names()
            )
            assert names == ["notes"]
            assert await connection.scalar(text("SELECT count(*) FROM notes")) == 0


def test_test_database_refuses_persistent_sqlite(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="in-memory"):
        Database.for_test(url=f"sqlite:///{tmp_path / 'real.db'}")


def test_test_database_rejects_tables_outside_its_schema() -> None:
    shared = Table("items", MetaData(schema="public"), Column("id", Integer))
    composition = Composition(
        features=[Feature(name="items", integrations=[Tables(shared)])],
        integrations=[Database.for_test()],
    )
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert "explicit schema" in report.issues[0].message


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
            name="items", integrations=[Tables(Item)], lifespan=use_schema
        )
        app = Composition(
            features=[feature], integrations=[Database.for_test(url=observer.url)]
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
