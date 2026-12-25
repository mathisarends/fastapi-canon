# 17. Database migrations

Install `fastapi-canon[migrations]` and point the CLI at your app:

```toml
[database]
app = "app.main:create_app"
```

```console
fastapi-canon db init
fastapi-canon db revision --autogenerate -m "create orders" --rev-id 0001
fastapi-canon db upgrade head
fastapi-canon db check
```

Declare the directory from `Path(__file__)`:

```python
database = Database(
    url=settings.database_url,
    migrations=AlembicMigrations(directory=Path(__file__).parent / "migrations"),
)
```

Run `upgrade` once before starting workers. `fastapi-canon db tables` lists table owners
offline.

## Drop tables and columns

Autogeneration refuses to drop anything you did not name:

```console
fastapi-canon db revision --autogenerate -m "remove notes" --allow-drop-table sales.notes --allow-drop-column users.nickname
```

`AlembicMigrations.revision()` takes `allow_drop_tables=` and `allow_drop_columns=`.

## Keep retired columns

Pass the full schema as `metadata=` while the database holds columns your models dropped:

```python
full = MetaData(naming_convention=Base.metadata.naming_convention)
for table in Base.metadata.tables.values():
    table.to_metadata(full)
full.tables["users"].append_column(Column("nickname", String(80)))

migrations = AlembicMigrations(
    directory=Path(__file__).parent / "migrations", metadata=full
)
```

## Run from Python

```python
from fastapi_canon.integrations.database import MigrationError, run_migrations

try:
    run_migrations("app.main:create_app", "upgrade", "head")
except MigrationError as error:
    raise SystemExit(str(error)) from error
```

In a custom Alembic `env.py`, call `run_alembic_environment()`.

## Test migrations

Build `app` with a scratch database URL:

```python
from fastapi_canon.integrations.database import InstalledDatabase, installed_database


@pytest.fixture
async def migrated(app: FastAPI) -> AsyncIterator[AsyncEngine]:
    installed: InstalledDatabase | None = installed_database(app)
    assert installed is not None and installed.migrations is not None
    async with installed.database.open_engine() as engine:
        await installed.migrations.upgrade(engine)
        yield engine
```

---

Previous: [16. Logging](16-logging.md) · [Docs](README.md) · Next: [20. Routers](20-routers.md)
