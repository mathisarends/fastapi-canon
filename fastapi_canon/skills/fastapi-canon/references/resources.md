# Choose a transaction boundary

Import `Database` from `fastapi_canon.integrations`. Pair
`Feature(tables=[ProjectRow])` with `Composition(database=Database(url=...))`.
Inject `AsyncSession` into repositories. The request commits on success and
rolls back when an exception escapes.

Run migrations with the application's own tooling. Use `fastapi-canon db tables`
to inspect declared tables offline.

- Use `Inject[T]` to share the handler's transaction.
- In a message or event stream, socket loop or listener, use `Inject[Scoped[T]]` for a fresh
  transaction per call. Register `T` with async `__call__` at REQUEST scope.
- For several calls in one transaction, register the service class `T` at REQUEST
  scope. Accept `services: Inject[ServiceScope[T]]` and use
  `async with services() as service:`. Exit before yielding or waiting for input.

Run a `Background` group in the API with `Composition(background=[group])` or in its own
process with `Composition(workers=[Worker("scheduler", background=[group])])` and
`fastapi-canon worker scheduler`. Events, periodic runs and queue items each get a fresh
REQUEST scope. Listeners use APP scope. Pass business IDs explicitly, since handlers have
no HTTP identity.
