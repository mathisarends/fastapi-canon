# 5. Application

Features bundle routes, services and startup code. An `Application` serves them, a
[`Worker`](13-background.md#run-a-worker) runs their background jobs.

## Features

```python
from dishka import Provider, Scope, provide

from fastapi_canon import Application, Feature, Inject, Router


class ProjectProvider(Provider):
    repository = provide(
        SqlProjectRepository, provides=ProjectRepository, scope=Scope.REQUEST
    )
    service = provide(ProjectService, scope=Scope.REQUEST)


router = Router(prefix="/projects", tags=["projects"])


@router.get("/{project_id}", raises=[project_not_found])
async def get_project(project_id: str, service: Inject[ProjectService]) -> Project:
    return await service.get(project_id)


projects = Feature(name="projects", routers=[router], providers=[ProjectProvider])
app = Application("shop-api", features=[projects])
```

```console
fastapi-canon serve --app shop.api:app
```

`Inject[T]` works in routes, event streams, WebSocket methods and FastAPI dependencies.
Canon checks the result before the app starts.

Name the service with `Service(name="shop-api", version="2.1")` to set the OpenAPI title
and version. For another ASGI server or your own instance, call `app.build(FastAPI())`.

## A shared prefix

```python
from app.projects.feature import projects
from app.users.feature import users

application = Application(
    prefix="/api/v1",
    features=[projects, users],
)
```

For root gates, use `router_factory=lambda: Router(prefix="/api/v1", requires=signed_in)`
instead of `prefix=`.

### Health and readiness routes

Include probes on the app to keep them outside the prefix and gates. Include them before
`build()`, which does not check or document routes added later:

```python
health = Router(namespace="health")


@health.get("/ready", raises=[service_not_ready])  # also in a feature's raises=
async def ready(database: Inject[ProjectDatabase]) -> None:
    await database.ping()


app = FastAPI()
app.include_router(health)
application.build(app)
```

## Feature lifespans

```python
from collections.abc import AsyncIterator


async def check_search(search: Inject[SearchClient]) -> None:
    await search.ping()


async def register_instance(search: Inject[SearchClient]) -> AsyncIterator[None]:
    await search.register()
    try:
        yield
    finally:
        await search.unregister()


search = Feature(
    name="search",
    routers=[router],
    providers=[SearchProvider],
    lifespan=[check_search, register_instance],
)
```

Pass one async function or a list. Inject only APP services.
Hooks start in feature and list order. Yield once for cleanup in reverse order.
For loops and queues, use [background jobs](13-background.md).

### Fail fast on settings

Install `fastapi-canon[settings]`. Register each `Settings` model with a cached APP provider.
Set options in `model_config`, not as class keywords.

```python
from pydantic import Field, PositiveInt, SecretStr
from pydantic_settings import SettingsConfigDict

from fastapi_canon import ref
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.settings import Settings


class DatabaseSettings(Settings):
    model_config = SettingsConfigDict(
        env_prefix="DATABASE_", env_file=".env", extra="ignore"
    )

    url: SecretStr = Field(description="Connection URL")
    pool_size: PositiveInt = 10
    echo: bool = False


class DatabaseProvider(Provider):
    @provide(scope=Scope.APP)
    def settings(self) -> DatabaseSettings:
        return DatabaseSettings()


settings = ref(DatabaseSettings)
database = Feature(name="database", providers=[DatabaseProvider])
application = Application(
    features=[database],
    integrations=[
        Database(url=settings.url, engine_options={"echo": settings.echo}),
    ],
)
```

`ref()` defers a value until startup. [`Logging`](16-logging.md#share-configuration-across-packages)
takes its level the same way.

| Action | Settings |
| --- | --- |
| `application.check()` | Checks declarations without resolving providers |
| App, worker or standalone container startup | Resolves settings and their dependencies before logging and lifespans |
| `settings export` | Prints a dotenv template or creates a new file. Secrets, URL passwords and factory defaults stay hidden. |
| `settings check` | Loads settings without starting jobs or lifespans |

Target an `Application`, `Worker` or synchronous factory. Keep settings construction out of module imports.

```console
fastapi-canon settings export app:application --output .env.example
fastapi-canon settings check app:application
```

```dotenv
# DatabaseSettings
# Connection URL
# Required | secret
DATABASE_URL=
# Optional | integer
# DATABASE_POOL_SIZE=10
# Optional | boolean
# DATABASE_ECHO=false
```

## Middleware

```python
application = Application(
    features=[projects],
    middleware=[
        Middleware(CORSMiddleware, allow_origins=origins),
        Middleware(GZipMiddleware, minimum_size=1000),
    ],
)
```

List the outermost first. The list wraps FastAPI's full stack, including 500 and
413 problems. `app.add_middleware()` runs inside it.

## Integrations

```python
from fastapi_canon.integrations.database import Database, Tables
from fastapi_canon.integrations.logging import Logging
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry

projects = Feature(
    name="projects",
    routers=[router],
    providers=[ProjectProvider],
    integrations=[Tables(ProjectRow), Instrumentation(ProjectRepository)],
)
app = Application(
    "shop-api",
    features=[projects],
    integrations=[Logging(), Database(url=url), Telemetry()],
)
```

| Integration | On `Feature` | On `Application` |
| --- | --- | --- |
| [Logging](16-logging.md) | | `Logging()` with the `logging` extra or `AccessLog()` without extras |
| [Database](09-database.md) | `Tables(OrderRow)` | `Database(url=url)` |
| [Telemetry](10-observability.md) | `Instrumentation(Repository)` | `Telemetry()` |
| [MCP](12-mcp.md) | `mcp = router.mcp` with `@mcp.tool()` or `McpMount(...)` | `Mcp()` |
| [WebRTC](11-webrtc.md) | `@router.webrtc(path)` | `WebRTC()` |
| [Your own](21-public-api.md#custom-integrations) | `part` | `service` |

Register each integration once. A missing registration fails the application check
with `canon.integrations.E001`.

## Testing

```python
app = application.for_test(features=["projects"]).override(FakeProvider).build()
```

See [testing](14-testing.md).

## Outside the app

Run one use case from a script. It gets its own container and REQUEST scope:

```python
user = await application.run(SeedAdmin, email=email, password=password, name=name)
```

A successful call commits the [database](09-database.md) transaction. An exception rolls back.
To share APP services across calls, use `async with application.container()`.

---

Previous: [4. WebSockets](04-websockets.md) · [Docs](README.md) · Next: [6. Client generation](06-codegen.md)
