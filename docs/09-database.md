# 9. Database

Let Canon own the engine, per-request transactions and Alembic migrations.
Install `fastapi-canon[postgres,migrations]` or `fastapi-canon[sqlite,migrations]`;
add `sqlmodel` for SQLModel sessions.

## Configuration and ownership

```python
from fastapi_canon.integrations.database import AlembicMigrations, Database, Tables

database = Database(
    url=settings.database_url,
    migrations=AlembicMigrations(directory=Path(__file__).parent / "migrations"),
)

orders = Feature(
    name="orders",
    routers=[router],
    providers=[OrderProvider],
    integrations=[Tables(OrderRow, OrderLineRow)],
)
app = Composition(features=[orders], integrations=[database]).build(FastAPI())
```

Each feature contributes its tables. `postgresql://` and `sqlite://` URLs select
asyncpg and aiosqlite. The engine is created lazily and disposed on shutdown;
models, SQL and migration history stay yours. Startup checks that the database
is migrated but never migrates it.

| Option | Use |
| --- | --- |
| `engine_options={...}` | SQLAlchemy engine options such as `pool_size` |
| `session_class=` | `sqlmodel.ext.asyncio.session.AsyncSession` for SQLModel |
| `check_migrations_on_startup=False` | when deployments check migrations separately |
| `engine_context=` | attach engine listeners for the engine's lifetime |

### Sharing a schema across processes

By default, the installed features define the schema. If a worker installs
only some features, declare the full set of table owners once.

```python
database = Database(
    url=settings.database_url,
    schema_features=[accounts, orders, payments],
    migrations=AlembicMigrations(directory="migrations"),
)
worker = Composition(features=[payments], integrations=[database])
```

Only table declarations come from `schema_features`. Every runtime table must
belong to the same feature in that set. Keep one migration history for the
shared database. You can target this `Database` directly in the CLI.

Even without Alembic, `Composition.check()` checks ownership, a shared naming
convention and foreign key targets. Declare each table once and include the
referenced tables. For a manually maintained schema, use
`AlembicMigrations(metadata=..., directory=...)` and omit feature tables.

### Isolated tests

```python
app = composition.for_test(
    features=["accounts", "orders"],
    integrations=[Database.for_test()],
).build(FastAPI())

with TestClient(app) as client:
    response = client.get("/orders")
```

Each test engine gets a temporary SQLite file. Overlapping requests use
separate connections. Canon removes the file after disposing the engine.
Include foreign key targets in the selection.

If your models use named schemas, pass `Database.for_test(flatten_schemas=True)`
for SQLite. For example, `sales.orders` becomes `orders` and can still reference
`users`. Use the original SQLAlchemy models for queries. Write raw SQL with
unqualified table names.

Choose unique table names across all selected schemas, including the default
schema. `Composition.check()` reports both tables and their owners if names
collide, including names that differ only by ASCII case.

For PostgreSQL use `Database.for_test(url=test_url)` with a dedicated test
database and permission to create schemas. Each engine gets a private schema.
Close all transactions before teardown. If a lock blocks cleanup, Canon
reports the schema name so you can remove it after releasing the lock.

PostgreSQL tests and SQLite tests without flattening require unqualified
table names. Test migrations separately.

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

## Short scopes for workers and streams

Long-running work must not hold a request session. Inject a `Scoped` use case,
and each call gets its own session and transaction:

```python
class TurnProvider(Provider):
    prepare_turn = provide(PrepareTurn, scope=Scope.REQUEST)

    @provide(scope=Scope.APP)
    def prepare(self, container: AsyncContainer) -> Scoped[PrepareTurn]:
        return Scoped(container, PrepareTurn)


async def process_turn(
    turn_id: str, prepare: Scoped[PrepareTurn], engine: TurnEngine
) -> None:
    plan = await prepare(turn_id)  # commits and closes its session
    await engine.run(plan)  # no database connection held here
```

Use `ServiceScope` when several calls must share one transaction:
`async with service_scope() as service: ...`.

### Authenticated streams

On a router with [`requires=signed_in`](05-composition.md#access-gates),
inject the factory directly into the SSE or WebSocket handler. Each call opens
a fresh REQUEST scope with the same verified actor.

```python
class TaskProvider(Provider):
    service = provide(TaskService, scope=Scope.REQUEST)

    @provide(scope=Scope.APP)
    def tasks(self, container: AsyncContainer) -> ServiceScope[TaskService]:
        return ServiceScope(container, TaskService)


router = APIRouter(prefix="/tasks", requires=signed_in)
channel = WebSocketChannel(namespace="tasks")


@router.get("/recent", response_class=EventSourceResponse)
@channel.stream()
async def recent(
    tasks: Inject[ServiceScope[TaskService]],
) -> AsyncIterator[TaskResponse]:
    async with tasks() as service:
        items = await service.list_recent()
    for task in items:
        yield to_response(task)


router.include_channel(channel, path="/rpc")
```

Close the scope before yielding or waiting for the next message. The factory
carries verified identities only. Recheck changing permissions in the service.
Directly injected `Scoped[T]` works the same way. [Background handlers](13-background.md)
receive no request identity. Pass business IDs in the job.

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
Your store must commit both changes atomically. Bind both adapters to the
same transaction in your [request provider](../examples/database/outbox.py).
If you use Canon's optional `Database` integration, inject the same
REQUEST-scoped `AsyncSession` into both.

```python
@router.delete("/projects/{project_id}")
@channel.method()
async def remove(project_id: int, delete_project: Inject[DeleteProject]) -> bool:
    return await delete_project(project_id)
```

Canon resolves the service for each HTTP request or WebSocket RPC. Your
application owns the connection, schema, event format and delivery policy.
Canon requires no particular database, outbox table or worker.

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
[tool.fastapi-canon.database]
target = "app.main:create_app"
```

```console
uv run fastapi-canon db init
uv run fastapi-canon db revision --autogenerate -m "create orders"
uv run fastapi-canon db upgrade head
uv run fastapi-canon db check
```

Revisions are ordinary Alembic files. Run `upgrade` once per deployment, before
the workers start.

Inspect table owners and foreign keys offline with
`fastapi-canon db tables`. If autogeneration would drop a table, Canon lists
unapproved names and writes no revision. Check the target and feature selection.

For intentional removals, pass each name exactly as reported.

```console
fastapi-canon db revision --autogenerate -m "remove old notes" --allow-drop-table notes --allow-drop-table sales.drafts
```

In Python, pass `allow_drop_tables=["notes", "sales.drafts"]` to
`AlembicMigrations.revision()`. This guard covers autogenerated table drops
in upgrades only. Review all generated changes before applying them.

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
