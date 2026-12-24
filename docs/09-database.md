# 9. Database

Let Canon own the engine, per-request transactions and Alembic migrations.
Install `fastapi-canon[postgres,migrations]` or `fastapi-canon[sqlite,migrations]`;
add `sqlmodel` for SQLModel sessions.

## Configuration and ownership

```python
from fastapi_canon.integrations.database import AlembicMigrations, Database

database = Database(
    url=settings.database_url,
    migrations=AlembicMigrations(directory=Path(__file__).parent / "migrations"),
)

orders = Feature(
    name="orders",
    routers=[router],
    providers=[OrderProvider],
    tables=[OrderRow, OrderLineRow],
)
app = Composition(features=[orders], database=database).build(FastAPI())
```

Pass mapped classes or SQLAlchemy `Table` objects to `tables=`.
`postgresql://` selects asyncpg and `sqlite://` selects aiosqlite.
Canon creates the engine on demand and disposes it at shutdown.
Startup checks migrations without applying them.

| Option | Use |
| --- | --- |
| `engine_options={...}` | SQLAlchemy engine options such as `pool_size` |
| `session_class=` | `sqlmodel.ext.asyncio.session.AsyncSession` for SQLModel |
| `check_migrations_on_startup=False` | when deployments check migrations separately |
| `engine_context=` | attach engine listeners for the engine's lifetime |

### Sharing a schema across processes

If a worker installs only some features, declare all table owners once.

```python
database = Database(
    url=settings.database_url,
    schema_features=[accounts, orders, payments],
    migrations=migrations,
)
worker = Composition(features=[payments], database=database)
```

Only table declarations come from `schema_features`, and each runtime table
keeps its owner. Target this `Database` in the CLI.

Even without Alembic, `Composition.check()` checks ownership, a shared naming
convention and foreign key targets.

### Isolated tests

```python
app = composition.for_test(
    features=["accounts", "orders"],
    database=Database.for_test(),
).build(FastAPI())

with TestClient(app) as client:
    response = client.get("/orders")
```

Each test engine gets its own temporary SQLite file. Include foreign key
targets in the selection.

If your models use named schemas, pass `Database.for_test(flatten_schemas=True)`
for SQLite. `sales.orders` becomes `orders` and can still reference `users`.
Query with the original models and write raw SQL with unqualified table names.

Table names must be unique across the selected schemas, ignoring ASCII case.
`Composition.check()` reports collisions with their owners.

For PostgreSQL use `Database.for_test(url=test_url)` with a dedicated test
database and permission to create schemas. Each engine gets a private schema.
Close all transactions before teardown. Canon names a schema it could not drop.

PostgreSQL tests and SQLite tests without flattening require unqualified
table names. [Test migrations](#test-migrations) separately.

## One transaction per request

```python
class OrderProvider(Provider):
    scope = Scope.REQUEST
    repository = provide(SqlOrderRepository, provides=OrderRepository)
    service = provide(OrderService)


@router.post("/orders", status_code=201)
async def create_order(
    command: CreateOrder, service: Inject[OrderService]
) -> OrderView:
    return await service.create(command)
```

Repositories take an `AsyncSession`. Every dependency in a request shares it.
The request commits on success and rolls back when an exception escapes,
including declared errors.

### Keep a write when you raise

Run it as a [`Scoped[T]`](#short-scopes-for-workers-and-streams) use case. It
commits before returning.

```python
@router.post("/connections/{connection_id}/use", raises=[connection_revoked])
async def use(connection_id: int, revoke: Inject[Scoped[RevokeConnection]]) -> None:
    await revoke(connection_id)
    raise ConnectionRevoked
```

Test it with [`Database.for_test()`](#isolated-tests). Fakes never roll back.

```python
assert client.post("/connections/1/use").status_code == 410
assert client.get("/connections").json() == []
```

## Short scopes for workers and streams

To release the database connection before waiting for a model, a client or
the next event, register a use case with an async `__call__` at REQUEST scope.
Inject it as `Inject[Scoped[T]]`.

```python
from dishka import Provider, Scope, provide
from fastapi_canon import Inject, Scoped


class PrepareTurn:
    def __init__(self, turns: TurnRepository) -> None:
        self.turns = turns

    async def __call__(self, turn_id: str) -> TurnPlan:
        return await self.turns.prepare(turn_id)


class TurnProvider(Provider):
    prepare_turn = provide(PrepareTurn, scope=Scope.REQUEST)


@background.on(TurnRequested)
async def process_turn(
    event: TurnRequested,
    prepare: Inject[Scoped[PrepareTurn]],
    engine: Inject[TurnEngine],
) -> None:
    plan = await prepare(event.turn_id)
    await engine.run(plan)
```

Each call opens a fresh REQUEST scope. The session commits and closes before
`prepare` returns. An exception or cancellation rolls back that call. Return
data you can use after the session closes. A later failure in `engine.run`
cannot undo it.

Use `Inject[T]` when the operation should share the handler's transaction.
In a provider or service constructor, annotate the dependency as `Scoped[T]`.
An explicit provider for `Scoped[T]` takes precedence in its Dishka component.

### Authenticated streams

On a router with [`requires=signed_in`](05-composition.md#access-gates),
inject `Scoped[T]` directly into the SSE or WebSocket handler to keep the verified
actor across calls. To share one transaction across several service methods,
register a `ServiceScope[T]` factory and use `async with`.

```python
class TaskProvider(Provider):
    service = provide(TaskService, scope=Scope.REQUEST)

    @provide(scope=Scope.APP)
    def tasks(self, container: AsyncContainer) -> ServiceScope[TaskService]:
        return ServiceScope(container, TaskService)


router = Router(prefix="/tasks", requires=signed_in)
tasks = WebSocketNamespace("tasks")


@router.get("/recent", response_class=EventSourceResponse)
@tasks.stream()
async def recent(
    tasks: Inject[ServiceScope[TaskService]],
) -> AsyncIterator[TaskResponse]:
    async with tasks() as service:
        items = await service.list_recent()
    for task in items:
        yield to_response(task)


socket = WebSocket("/ws", namespaces=[tasks])
router.include_websocket(socket)
```

Close the scope before yielding or waiting for the
[next message](integrations/websockets/02-message-streams.md#database-work-in-a-stream).
The factory carries verified identities only. Recheck changing permissions in the service.

## Transactional outbox

Delete a project and record its cleanup in one transaction. Keep the files
under a unique storage key that survives the deletion and is never reused.

```python
@dataclass(frozen=True, slots=True)
class DeleteProject:
    projects: Projects
    events: ProjectEvents

    async def __call__(self, project_id: int) -> bool:
        storage_id = await self.projects.delete(project_id)
        if storage_id is None:
            return False
        await self.events.enqueue(ProjectDeleted(storage_id))
        return True
```

`Projects` and `ProjectEvents` are [application interfaces](../examples/database/projects.py).
Bind both adapters to the same transaction in your
[request provider](../examples/database/outbox.py). With Canon's `Database`,
inject the same REQUEST-scoped `AsyncSession` into both.

```python
@router.delete("/projects/{project_id}")
@tasks.method()
async def remove(project_id: int, delete_project: Inject[DeleteProject]) -> bool:
    return await delete_project(project_id)
```

Your application owns the connection, schema, event format and delivery policy.

After commit, a separate process reads pending events and acknowledges each
one only after its work succeeded. A crash in between can repeat the effect.

For **at-least-once** delivery, retry unacknowledged events and treat a missing
file as deleted. For email, reuse a stable message ID with a provider that
supports idempotency.

Run `uv run python -m examples.database.outbox` for a single-reader example.
For multiple readers, implement atomic claims and recovery in your store.
[Background handlers](13-background.md#consume-an-outbox) can run the consumer.

## Migrations

```toml
[database]
target = "app.main:create_app"
```

Use `fastapi-canon.toml`, or `[tool.fastapi-canon.database]` in
`pyproject.toml`. Declare `directory=` from `Path(__file__)`. A relative path
is fixed against the working directory at declaration.

```console
fastapi-canon db init
fastapi-canon db revision --autogenerate -m "create orders" --rev-id 0001
fastapi-canon db upgrade head
fastapi-canon db check
```

Run `upgrade` once per deployment, before workers start. An image without
the configuration names the target.

```console
fastapi-canon db --database app.main:create_app upgrade head
```

From synchronous code, call
`run_migrations("app.main:create_app", "upgrade", "head")`.

`fastapi-canon db tables` lists owners and foreign keys offline. Autogeneration
refuses to drop a table or column until you pass its name.

```console
fastapi-canon db revision --autogenerate -m "remove notes" --allow-drop-table sales.notes --allow-drop-column users.nickname
```

`AlembicMigrations.revision()` takes `allow_drop_tables=` and
`allow_drop_columns=`. The guard covers upgrades only.

### Keep retired columns

While the database holds columns your models no longer declare, pass
the full schema as `metadata=`. Autogeneration and `db check` keep them.

```python
full = MetaData(naming_convention=Base.metadata.naming_convention)
for table in Base.metadata.tables.values():
    table.to_metadata(full)
full.tables["users"].append_column(Column("nickname", String(80)))

migrations = AlembicMigrations(
    directory=Path(__file__).parent / "migrations", metadata=full
)
```

`metadata` may only add to the feature tables.

### Test migrations

```python
from fastapi_canon.integrations.database import installed_database


@pytest.fixture
async def migrated(app: FastAPI) -> AsyncIterator[AsyncEngine]:
    installed = installed_database(app)
    assert installed is not None and installed.migrations is not None
    async with installed.database.open_engine() as engine:
        await installed.migrations.upgrade(engine)
        yield engine
```

Build `app` with a scratch database URL.

## Locks

```python
await acquire_lock(allocation_key)  # an injected AcquireTransactionLock
```

On PostgreSQL this is a transaction advisory lock, released on commit or
rollback. SQLite raises `NotImplementedError` by default. If a test can run
without locking, opt in with `Database.for_test(sqlite_advisory_locks="ignore")`.

Runnable: [`examples/database`](../examples/database/README.md).

---

Previous: [8. File transfers](08-file-transfers.md) · [Learning path](README.md) · Next: [10. Observability](10-observability.md)
