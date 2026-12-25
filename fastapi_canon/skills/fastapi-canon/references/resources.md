# Choose a transaction boundary

Import `Database` from `fastapi_canon.integrations.database`. Pair
`Feature(tables=[ProjectRow])` with `Composition(database=Database(url=...))`.
Inject `AsyncSession` into repositories. The request commits on success and
rolls back when an exception escapes.

For Alembic migrations, see `fastapi-canon db --help`.

- Use `Inject[T]` to share the handler's transaction.
- In a message or event stream, socket loop or listener, use `Inject[Scoped[T]]` for a fresh
  transaction per call. Register `T` with async `__call__` at REQUEST scope.
- For several calls in one transaction, register the service class `T` at REQUEST
  scope. Accept `services: Inject[ServiceScope[T]]` and use
  `async with services() as service:`. Exit before yielding or waiting for input.

Register a `Background` group on `Feature(jobs=[jobs])`. Events, periodic
runs and queue items each get a fresh REQUEST scope. Long-running listeners
use APP scope. Pass business IDs explicitly, since jobs have no HTTP identity.
