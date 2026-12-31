# Choose a transaction boundary

Import `Database` and `Tables` from `fastapi_canon.integrations.database`. Pair
`Feature(name="projects", integrations=[Tables(ProjectRow)])` with `Application(integrations=[Database(url=...)])`.
Inject `AsyncSession` into repositories. The request commits on success and
rolls back when an exception escapes.

Run migrations with the application's own tooling. Use `fastapi-canon db tables`
to inspect declared tables offline.

- Use `Inject[T]` to share the handler's transaction.
- For a separate transaction, register `T` at REQUEST scope. Accept
  `services: Inject[Scoped[T]]` and use `async with services.open() as service:`.
  Calls inside the block share a transaction. Exit before yielding or waiting for input.

Run a `Background` group in the API with `Application(background=[group])` or in its own
process with `Worker("scheduler", features=[...], background=[group])` and
`fastapi-canon worker --app module:scheduler`. Events, periodic runs and queue items each get a fresh
REQUEST scope. Listeners use APP scope. Pass business IDs explicitly, since handlers have
no HTTP identity.
