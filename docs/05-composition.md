# 5. Composition

Grow from one router to an application: features bundle routes, services and
startup code, and `Composition` assembles them into one FastAPI app.

Set `service="projects"` on `Composition` to identify the application to
integrations. See [observability](10-observability.md) to enable structured
logging and share the service identity with tracing.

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
app = Composition(features=[projects]).build(FastAPI())
```

A feature is everything one slice of your app contributes. `Composition` builds
one Dishka container from all providers, installs routes in order, collects
every declared error and validates the result before the app starts.

`Inject[T]` works in routes, SSE streams, WebSocket methods and ordinary FastAPI
dependencies, without `@inject`.

Register [WebSockets](04-websockets.md) with `Feature(sockets=[socket])`.
A feature can serve sockets on their own or alongside HTTP routers. A router's
prefix and gates apply only to sockets registered on that router.

Register [background handlers](13-background.md) on a feature with
`Feature(background=[background])`. They start with FastAPI.
For a dedicated process, use `build(app, background=False)` in the API
and `await composition.run_background()` in the other process.

## Bundles

Use a `Bundle` to install and select related features together.

```python
from fastapi_canon import Bundle, Composition

kernel = Bundle(name="kernel", features=[auth, users])
sales = Bundle(name="sales", features=[orders, prices])
composition = Composition(bundles=[kernel, sales], features=[health])
test_app = composition.for_test(bundles=[sales], features=[health]).build(FastAPI())
```

Canon installs bundles in order, then standalone features. Each bundle needs
at least one feature. Bundle and feature names must be unique.
Bundles share the application's container and URL prefix.

`composition.all_features` lists the full installation order,
`composition.features` only standalone features.

Select them by object or name in [tests](#testing),
[contract exports](22-contracts.md#export-an-installed-feature) and
[SDKs](06-codegen.md#configure).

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

## Access gates

Put credential extraction in `authentication/presentation/gates.py`.
Register the authentication service with Dishka.

```python
from uuid import UUID

from starlette.requests import HTTPConnection
from fastapi_canon import Inject, Router, authenticated, gate

from app.features.sessions.presentation import errors


@authenticated(error=login_required)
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

The return annotation decides what `@gate` does:

| Annotation | Behavior |
| --- | --- |
| `bool` | Only `True` grants access. Set `denied=errors.access_denied` to replace the default `forbidden` problem. |
| A concrete class | `Inject[T]` supplies the value to handlers, later gates and services. An exception from `raises=` denies access. |

When the same user acts throughout a request, take `current_user: CurrentUser` in
the service constructor and register the service at `Scope.REQUEST`. See the reference
service's [task routes](../examples/reference-service/src/app/features/tasks/presentation/router.py).

- Raise the declared 401 exception for invalid credentials.
- Return plain data, not an open resource. The gate's REQUEST scope closes before a
  stream or WebSocket starts. See [how long a value lives](20-routers.md#protect-websocket-operations).
- Give each gate on an operation its own class, and remove Dishka providers for it.
  A SESSION service reads the value with `from_context(Session, scope=Scope.SESSION)`.
- Every route inherits the gates' 401, 403 and 404 responses. Keep list and create
  routes on the collection router outside this gate.
- Use `Router(requires=signed_in)` to protect all included operations.
  Operation gates add checks. All gates in `requires=[first, second]` must pass.
  Keep public routes on a separate router. Raw Starlette routes cannot run gates.
- To end a WebSocket when a login expires, set
  `expires_at=lambda login: login.expires_at` on `@authenticated`.
  Return [Unix seconds](integrations/websockets/03-connections-and-events.md#authentication-and-credential-expiry).
- For token renewal, use a separate authenticator on a public router.
  See [Bearer authentication](../examples/reference-service/src/app/authentication/presentation/gates.py).

## A shared prefix

Set `prefix=` once for all features. Import each
feature by name to keep the application modules easy to identify.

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

## Integrations

```python
from fastapi_canon.integrations.mcp import Mcp, McpMount
from fastapi_canon.integrations.opentelemetry import Telemetry

projects = Feature(
    name="projects",
    routers=[router],
    mcp=[McpMount(server=projects_mcp, namespace="projects")],
    instrumentation=[ProjectRepository],
)
app = Composition(
    features=[projects],
    mcp=Mcp(path="/mcp"),
    telemetry=Telemetry(),
).build(FastAPI())
```

| Integration | On `Feature` | On `Composition` |
| --- | --- | --- |
| [Database](09-database.md) | `tables=` | `database=` |
| [Telemetry](10-observability.md) | `instrumentation=` | `telemetry=` |
| [MCP](12-mcp.md) | `mcp=` | `mcp=` |
| [WebRTC](11-webrtc.md) | `webrtc=` | `webrtc=`, optional |
| Your own | `integrations=[part]` | `integrations=[service]` |

Check available settings with `inspect.signature(Composition)`.

If your `Integration` subclass takes no arguments, set
`auto_enable: ClassVar[bool] = True` to let Canon create one shared instance
when a feature needs it. Explicit configuration takes precedence.

If it adds routes, apply the `prefix` and `dependencies` of
`context.root_router` to keep the shared gates.

## Testing

Export `Composition` next to `app` for tests.

```python
from fastapi_canon.testing import running


async def test_lists_orders() -> None:
    ada = CurrentUser(id=1)
    selected = composition.for_test(features=["orders"], database=Database.for_test())
    app = selected.override(signed_in.returning(ada)).build(FastAPI())
    async with running(app) as services:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/orders")).json() == []

        repository = await services.get(OrderRepository)
        async with services.request(ada) as request:
            orders = await request.get(Orders)
```

`running(app)` runs startup and shutdown. `get()` resolves APP services.
`request(...)` opens a REQUEST scope with gate values for `Inject[T]`.

`for_test` installs only the named features' routes, lifespans, checks and
integration parts. Every feature keeps its providers, errors and exception
handlers.

Omitted integrations keep their settings, including the production database.
Pass a replacement, `None` to disable one or `[]` for your own.

`override` replaces a gate's result. Given a provider, it replaces bindings of
features or an integration's `providers()`. Wrap one with a Dishka decorator in
`final_providers()`; rebinding there fails preflight.

## Outside the app

To run one use case from a script or CLI command, pass its registered class
as the first positional argument. Dishka resolves the constructor dependencies.
Canon forwards the remaining arguments to the instance's async `__call__` method.

```python
user = await composition.run(SeedAdmin, email=email, password=password, name=name)
```

Each call opens a standalone container and a fresh REQUEST scope. Both close
before you receive the result. With [Database](09-database.md), a successful
call commits and an exception rolls back. The call skips FastAPI startup,
feature lifespans and background handlers.

To share APP services across calls, open `composition.container()` with
`async with` and use [`Scoped` or `ServiceScope`](09-database.md#short-scopes-for-workers-and-streams).
Put error definitions needed by a worker in its features.

## Check before you deploy

```console
fastapi-canon check composition --app app.main:app
```

Reports missing providers, conflicting errors and undocumented responses. See
[checks and diagnostics](23-checks-and-diagnostics.md).

Runnable: [feature showcase](../examples/showcase/README.md).

---

Previous: [4. WebSockets](04-websockets.md) · [Learning path](README.md) · Next: [6. Client generation](06-codegen.md)
