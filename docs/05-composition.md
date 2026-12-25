# 5. Composition

Grow from one router to an application: features bundle routes, services and
startup code, and `Composition` assembles them into one FastAPI app.

Set `Composition(service="projects")` to name the app in
[logs and traces](10-observability.md).

## Features

```python
from dishka import Provider, Scope, provide
from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Inject, Router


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
composition = Composition(features=[projects])
app = composition.build(FastAPI())
```

`Composition` builds one Dishka container from all providers, installs routes
in order, collects every declared error and validates the result before the
app starts.

`Inject[T]` works in routes, event streams, WebSocket methods and ordinary FastAPI
dependencies, without `@inject`.

[WebSocket operations](04-websockets.md) declared on a feature's routers share
one connection at `/ws`. Configure it with `Composition(websocket=WebSocket(...))`.

### Export the composition

Export `composition` next to `app` for [tests](14-testing.md) and workers.
To run jobs separately, pass `background=False` to `build()` and run
`await composition.run_background()` in a worker.

## Bundles

Use a `Bundle` to install and select related features together.

```python
from fastapi_canon import Bundle, Composition

kernel = Bundle(name="kernel", features=[auth, users])
sales = Bundle(name="sales", features=[orders, prices])
composition = Composition(bundles=[kernel, sales], features=[health])
test_app = composition.for_test(bundles=[sales], features=[health]).build(FastAPI())
```

Canon installs bundles in order, then standalone features. Bundle and feature
names must be unique. Bundles share the application's container and URL prefix.

`composition.all_features` lists the installation order.
`composition.features` contains only standalone features.

Select bundles and features by object or name in tests,
[contract exports](22-contracts.md#export-an-installed-feature) and
[SDK targets](06-codegen.md#configure).

## Feature lifespans

Start and stop a service with the feature that owns it. For loops, listeners and
queues, prefer [background handlers](13-background.md).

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

Lifespans start in feature order and stop in reverse. Injected services must be
APP-scoped.

### Fail fast on settings

Checks never resolve services. Inject the settings into a lifespan, so a missing
value stops startup instead of the first request.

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

If the object is already loaded, return that instance from the provider.

## Access gates

Put credential extraction in `authentication/presentation/gates.py`.
Register its service with Dishka.

```python
from starlette.requests import HTTPConnection
from fastapi_canon import Inject, Router, authenticated, gate

from app.features.sessions.presentation import errors


@authenticated(denied=login_required, raises=[login_unavailable])
async def signed_in(
    connection: HTTPConnection,
    auth: Inject[AuthenticationService],
) -> CurrentUser:
    return await auth.authenticate(extract_token(connection))


@gate(requires=signed_in, raises=[errors.not_found, errors.access_denied])
async def open_session(
    session_id: UUID,
    user: Inject[CurrentUser],
    sessions: Inject[SessionAccess],
) -> Session:
    return await sessions.open(session_id, user.id)


router = Router(prefix="/{session_id}", requires=open_session)


@router.post("/star")
async def star(session: Inject[Session], sessions: Inject[Sessions]) -> SessionResponse:
    return await sessions.star(session)
```

Use `denied=` for 401 on `@authenticated(...)` and 403 on a boolean `@gate()`.
The return annotation determines gate behavior.

| Annotation | Behavior |
| --- | --- |
| `bool` | Only `True` grants access. Set `denied=errors.access_denied` to replace the default `forbidden` problem. |
| A concrete class | `Inject[T]` supplies the value to handlers, later gates and services. An exception from `raises=` denies access. |

Other gates can read `Header()`, `Cookie()` or `Query()`:

```python
@gate(requires=signed_in)
def supported(x_client_version: Annotated[int, Header()]) -> bool:
    return x_client_version >= 3
```

A missing or invalid input answers 422 before its gate runs, or closes a handshake
with 1008. List the authentication gate first.

To use the user in a service, take `current_user: CurrentUser` in its constructor
and register it at `Scope.REQUEST`, as the reference service's
[task routes](../examples/reference-service/src/app/features/tasks/presentation/router.py) do.

- Raise the 401 exception for invalid credentials. List other failures in `raises=`.
- Return plain data, not an open resource. The gate's REQUEST scope closes before a
  event stream or WebSocket starts. See [how long a value lives](20-routers.md#protect-websocket-operations).
- Give each gate on an operation its own class, and remove Dishka providers for it.
  A SESSION service reads the value with `from_context(Session, scope=Scope.SESSION)`.
- Keep list and create routes outside this gate.
- `Router(requires=signed_in)` protects all operations.
  All router and operation gates must pass.
  Use a separate router for public routes. Raw Starlette routes cannot run gates.
- To end a WebSocket when a login expires, set
  [`expires_at=`](integrations/websockets/03-connections-and-lifecycle.md#authentication-and-credential-expiry)
  on `@authenticated`.
- To renew tokens, follow
  [Bearer authentication](../examples/reference-service/src/app/authentication/presentation/gates.py).

## A shared prefix

Set `prefix=` once for all features.

```python
from app.projects.feature import projects
from app.users.feature import users

composition = Composition(
    prefix="/api/v1",
    features=[projects, users],
)
```

For a custom root router, replace `prefix=` with
`router_factory=lambda: Router(prefix="/api/v1", requires=signed_in)`.
Return a fresh router with shared settings only. Declare HTTP routes, WebSocket
operations and MCP tools, resources and prompts on a feature router.

### Health and readiness routes

Keep probes outside the prefix and root gates. Include a Canon `Router` on
the app before `build()`.

```python
health = Router(namespace="health")
app = FastAPI()
app.include_router(health)
composition.build(app)
```

Skip their access records with
[`RequestLogging(exclude_success=["/health"])`](10-observability.md#structured-logging).
Declare a readiness route's [503](02-errors.md#a-readiness-503).

## Middleware

```python
composition = Composition(
    features=[projects],
    middleware=[Middleware(CORSMiddleware, allow_origins=origins)],
)
```

Use `outer_middleware=` for middleware that wraps FastAPI's full stack, such as
CORS for [app-wide upload limits](08-file-transfers.md#limits). List each group
outermost first. Both groups resolve `Inject[T]` constructor parameters from the
application container.

### Trusted origins

CORS blocks neither WebSocket handshakes nor simple cross-site POSTs. With
cookie authentication, check the `Origin` header in a gate.

```python
@gate()
def trusted_origin(connection: HTTPConnection) -> bool:
    return connection.headers.get("origin") in origins
```

List it first in `requires=[trusted_origin, signed_in]` and compare the whole
origin, scheme included.

## Integrations

```python
from fastapi_canon.integrations.opentelemetry import Telemetry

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
| [Background](13-background.md) | `jobs=[background]` | `build(app, background=False)` |
| [Database](09-database.md) | `tables=`, optional | `database=`, required |
| [Telemetry](10-observability.md) | `instrumentation=`, optional | `telemetry=`, required |
| [MCP](12-mcp.md) | `@router.mcp.*` or `mcp_mounts=` | `mcp=`, required |
| [WebRTC](11-webrtc.md) | `@router.webrtc(path)` | `webrtc=`, optional |
| [Your own](21-public-api.md#custom-integrations) | `integrations=[part]` | `integrations=[service]`, optional with `auto_enable` |

A feature that uses an integration without its required setting fails with
`canon.integrations.E001`.

## Testing

Select features, replace providers and gate results, and run the app as shown in
[Testing](14-testing.md).

## Outside the app

To run one use case from a script or CLI command, pass its registered class.
Canon forwards the remaining arguments to its async `__call__` method.

```python
user = await composition.run(SeedAdmin, email=email, password=password, name=name)
```

Each call opens a standalone container and a fresh REQUEST scope, and closes
both before returning. With [Database](09-database.md), a successful
call commits and an exception rolls back. The call skips FastAPI startup,
feature lifespans and background handlers.

To share APP services across calls, open `composition.container()` with
`async with` and use [`Scoped` or `ServiceScope`](09-database.md#short-scopes-for-workers-and-streams).
Put error definitions needed by a worker in its features.

## Check before you deploy

```console
fastapi-canon check composition --app app.main:app
fastapi-canon check errors src --fail-on warning
```

The first reports missing providers, conflicting errors and undocumented
responses. Only the second finds
[exceptions missing from `raises=`](07-error-checking.md). See
[checks](23-checks-and-diagnostics.md).

Runnable: [feature showcase](../examples/showcase/README.md).

---

Previous: [4. WebSockets](04-websockets.md) · [Learning path](README.md) · Next: [6. Client generation](06-codegen.md)
