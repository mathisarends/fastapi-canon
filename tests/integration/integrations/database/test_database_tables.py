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

from fastapi_canon import Composition, Feature
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations
from fastapi_canon.integrations.database import (
    AlembicMigrations,
    Database,
    MigrationError,
    SchemaCleanupError,
)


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

    items = Feature(name="items", integrations=FeatureIntegrations(tables=[Item]))
    notes = Feature(
        name="notes",
        lifespan=use_engine,
        integrations=FeatureIntegrations(tables=[Schema.metadata.tables["notes"]]),
    )

    ready = Composition(
        features=[items], integrations=AppIntegrations(database=database)
    ).build(FastAPI())
    async with asyncio.timeout(10), ready.router.lifespan_context(ready):
        assert ready.state.dishka_container is not None
    incomplete = Composition(
        features=[items, notes], integrations=AppIntegrations(database=database)
    ).build(FastAPI())
    async with asyncio.timeout(10):
        with pytest.raises(MigrationError, match="schema is incomplete"):
            async with incomplete.router.lifespan_context(incomplete):
                pytest.fail("Startup must require the notes table")
    assert engines == []


@pytest.mark.parametrize(
    ("metadata", "second", "message"),
    [
        (None, FeatureIntegrations(tables=[Item]), "'items' and 'copies'"),
        (Schema.metadata, FeatureIntegrations(tables=[Note]), "declares metadata="),
        (None, FeatureIntegrations(tables=[Tag]), "naming conventions"),
    ],
    ids=["duplicate-table", "explicit-metadata", "naming-conventions"],
)
def test_conflicting_table_declarations_fail_the_composition_check(
    tmp_path: Path, metadata: MetaData | None, second: FeatureIntegrations, message: str
) -> None:
    database = Database(
        url="sqlite://",
        migrations=AlembicMigrations(directory=tmp_path, metadata=metadata),
    )
    composition = Composition(
        features=[
            Feature(name="items", integrations=FeatureIntegrations(tables=[Item])),
            Feature(name="copies", integrations=second),
        ],
        integrations=AppIntegrations(database=database),
    )

    report = composition.check(FastAPI())

    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert message in report.issues[0].message


def test_tables_accept_only_mapped_classes_and_tables() -> None:
    with pytest.raises(FeatureConfigurationError, match="mapped classes or Table"):
        FeatureIntegrations(tables=[Schema])


def test_ownership_is_checked_without_migrations() -> None:
    composition = Composition(
        features=[
            Feature(name="items", integrations=FeatureIntegrations(tables=[Item])),
            Feature(name="copies", integrations=FeatureIntegrations(tables=[Item])),
        ],
        integrations=AppIntegrations(database=Database(url="sqlite://")),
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
        features=[
            Feature(name="worker", integrations=FeatureIntegrations(tables=[jobs]))
        ],
        integrations=AppIntegrations(database=Database(url="sqlite://")),
    )
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert "worker" in report.issues[0].message
    assert "jobs.owner" in report.issues[0].message
    assert target in report.issues[0].message


def test_runtime_tables_cannot_be_omitted_from_the_declared_schema() -> None:
    items = Feature(name="items", integrations=FeatureIntegrations(tables=[Item]))
    notes = Feature(name="notes", integrations=FeatureIntegrations(tables=[Note]))
    composition = Composition(
        features=[notes],
        integrations=AppIntegrations(
            database=Database(url="sqlite://", schema_features=[items])
        ),
    )
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert "notes" in report.issues[0].message
    assert "schema_features" in report.issues[0].hint


async def test_selected_tables_are_fresh_for_each_test_app() -> None:
    composition = Composition(
        features=[
            Feature(name="items", integrations=FeatureIntegrations(tables=[Item])),
            Feature(name="notes", integrations=FeatureIntegrations(tables=[Note])),
        ],
        integrations=AppIntegrations(database=Database(url="sqlite://")),
    ).for_test(
        features=["notes"], integrations=AppIntegrations(database=Database.for_test())
    )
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
        assert path.is_file()
        other = await second.state.dishka_container.get(AsyncEngine)
        async with other.connect() as connection:
            names = await connection.run_sync(
                lambda sync: inspect(sync).get_table_names()
            )
            assert names == ["notes"]
            assert await connection.scalar(text("SELECT count(*) FROM notes")) == 0
    assert not path.exists()


async def test_overlapping_sqlite_requests_isolate_uncommitted_writes() -> None:
    composition = Composition(
        features=[
            Feature(name="items", integrations=FeatureIntegrations(tables=[Item]))
        ],
        integrations=AppIntegrations(database=Database.for_test()),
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
    composition = Composition(
        features=[
            Feature(name="items", integrations=FeatureIntegrations(tables=[shared]))
        ],
        integrations=AppIntegrations(database=Database.for_test()),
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
        composition = Composition(
            features=[
                Feature(name="items", integrations=FeatureIntegrations(tables=[items]))
            ],
            integrations=AppIntegrations(database=Database.for_test(url=owner.url)),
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
            integrations=FeatureIntegrations(tables=[Item]),
            lifespan=use_schema,
        )
        app = Composition(
            features=[feature],
            integrations=AppIntegrations(database=Database.for_test(url=observer.url)),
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
