# 5. Composition

Features bundle routes, services and startup code. `Composition` assembles them into one app.

## Features

```python
from dishka import Provider, Scope, provide
from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Inject, Router, public


class ProjectProvider(Provider):
    repository = provide(
        SqlProjectRepository, provides=ProjectRepository, scope=Scope.REQUEST
    )
    service = provide(ProjectService, scope=Scope.REQUEST)


router = Router(prefix="/projects", requires=public, tags=["projects"])


@router.get("/{project_id}", raises=[project_not_found])
async def get_project(project_id: str, service: Inject[ProjectService]) -> Project:
    return await service.get(project_id)


projects = Feature(name="projects", routers=[router], providers=[ProjectProvider])
composition = Composition(features=[projects])
app = composition.build(FastAPI())
```

`Inject[T]` works in routes, event streams, WebSocket methods and FastAPI dependencies.
`build()` checks the result before the app starts.

## Bundles

Group features to install, test or [export](22-contracts.md) them together:

```python
from fastapi_canon import Bundle, Composition

kernel = Bundle(name="kernel", features=[auth, users])
sales = Bundle(name="sales", features=[orders, prices])
composition = Composition(bundles=[kernel, sales], features=[health])
test_app = composition.for_test(bundles=[sales], features=[health]).build(FastAPI())
```

## Access gates

```python
router = Router(prefix="/projects", requires=signed_in)
```

See [authentication](15-authentication.md).

## A shared prefix

```python
from app.projects.feature import projects
from app.users.feature import users

composition = Composition(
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
health = Router(namespace="health", requires=public)


@health.get("/ready", raises=[service_not_ready])  # also in a feature's raises=
async def ready(database: Inject[ProjectDatabase]) -> None:
    await database.ping()


app = FastAPI()
app.include_router(health)
composition.build(app)
```

## Feature lifespans

```python
@asynccontextmanager
async def worker_lifespan(worker: Inject[ProjectWorker]) -> AsyncGenerator[None]:
    worker.start()
    try:
        yield
    finally:
        await worker.stop()


projects = Feature(name="projects", providers=[provider], lifespan=worker_lifespan)
```

Lifespans start in feature order and stop in reverse. They inject APP services only.
For loops and queues, use [background jobs](13-background.md).

### Fail fast on settings

Inject settings into a lifespan, so a missing value stops startup:

```python
class SettingsProvider(Provider):
    @provide(scope=Scope.APP)
    def settings(self) -> Settings:
        return Settings()


@asynccontextmanager
async def require_settings(settings: Inject[Settings]) -> AsyncGenerator[None]:
    yield


settings = Feature(
    name="settings", providers=[SettingsProvider], lifespan=require_settings
)
```

## Middleware

```python
composition = Composition(
    features=[projects],
    middleware=[Middleware(CORSMiddleware, allow_origins=origins)],
)
```

Use `outer_middleware=` to wrap FastAPI's full stack. List the outermost first.

## Integrations

```python
from fastapi_canon.integrations import Telemetry

projects = Feature(
    name="projects",
    routers=[router],
    instrumentation=[ProjectRepository],
)
app = Composition(features=[projects], telemetry=Telemetry()).build(FastAPI())
```

| Setting | On `Feature` | On `Composition` |
| --- | --- | --- |
| [Errors](02-errors.md) | `raises=[missing]` | `errors=ErrorOptions(...)` |
| [Background](13-background.md) | Not declared | `background=[group]`, `workers=[Worker(...)]` |
| [Database](09-database.md) | `tables=`, optional | `database=`, required |
| [Telemetry](10-observability.md) | `instrumentation=`, optional | `telemetry=`, required |
| [MCP](12-mcp.md) | `@router.mcp.*` or `mcp_mounts=` | `mcp=`, required |
| [WebRTC](11-webrtc.md) | `@router.webrtc(path)` | `webrtc=`, optional |
| [Your own](21-public-api.md#custom-integrations) | `integrations=[part]` | `integrations=[service]`, optional with `auto_enable` |

A feature that uses an integration without its required setting fails with
`canon.integrations.E001`.

## Testing

```python
app = (
    composition.for_test(features=["projects"]).override(FakeProvider).build(FastAPI())
)
```

See [testing](14-testing.md).

## Outside the app

Run one use case from a script. It gets its own container and REQUEST scope:

```python
user = await composition.run(SeedAdmin, email=email, password=password, name=name)
```

A successful call commits the [database](09-database.md) transaction. An exception rolls back.
To share APP services across calls, use `async with composition.container()`.

## Check before you deploy

```console
fastapi-canon check composition --app app.main:app
fastapi-canon check errors src --fail-on warning
```

Only the second finds [exceptions missing from `raises=`](07-error-checking.md).

Runnable: [feature showcase](../examples/showcase/README.md)

---

Previous: [4. WebSockets](04-websockets.md) · [Docs](README.md) · Next: [6. Client generation](06-codegen.md)
