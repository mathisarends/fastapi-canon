# Resources

`fastapi_canon.integrations.database` (`sqlite`/`postgres` + `migrations` extras):

```python
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations

database = Database(url=settings.database_url, migrations=AlembicMigrations(...))
projects = Feature(
    name="projects", integrations=FeatureIntegrations(tables=[ProjectRow])
)
Composition(features=[projects], integrations=AppIntegrations(database=database))
```

- Each request is one transaction: commit on success, rollback when an
  exception escapes. Repositories inject `AsyncSession` and never commit.
- For streams, socket loops and long-lived tasks, register a use case `T`
  with async `__call__` at REQUEST scope. Inject `Inject[Scoped[T]]` for one
  transaction per call. `Composition` supplies the wrapper automatically.
  To share one transaction across methods, provide `ServiceScope[T]` at APP
  scope and leave its `async with` block before yielding or waiting for input.
- Migrations: `fastapi-canon db revision --autogenerate`, `db upgrade head`.

Guide: [database](https://github.com/mathisarends/fastapi-canon/blob/main/docs/09-database.md).
