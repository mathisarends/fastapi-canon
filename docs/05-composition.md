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

from fastapi_canon import APIRouter, Composition, Feature, Inject


class ProjectProvider(Provider):
    repository = provide(
        SqlProjectRepository, provides=ProjectRepository, scope=Scope.REQUEST
    )
    service = provide(ProjectService, scope=Scope.REQUEST)


router = APIRouter(prefix="/projects", tags=["projects"])


@router.get("/{project_id}", raises=[project_not_found])
async def get_project(project_id: str, service: Inject[ProjectService]) -> Project:
    return await service.get(project_id)


projects = Feature(name="projects", routers=[router], providers=[ProjectProvider])
app = Composition(features=[projects]).build(FastAPI())
```

A feature is everything one slice of your app contributes. `Composition` builds
one Dishka container from all providers, installs routes in order, collects
every declared error and validates the result before the app starts.

`Inject[T]` works in routes, SSE streams, RPC methods and ordinary FastAPI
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
at least one feature. Bundle names must be unique. Feature names must be
unique across the application. Bundles share the application's container
and URL prefix.

Read `composition.all_features` for the full installation order.
`composition.features` contains only standalone features.

Select bundles and features by object or name in tests. You can also
[export their contracts](22-contracts.md#export-an-installed-feature) or
[generate an SDK](06-codegen.md#configure) for them.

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
Register the authentication service with Dishka. Canon supplies the verified
return value to gates, handlers and request-scoped services.

```python
from uuid import UUID

from starlette.requests import HTTPConnection
from fastapi_canon import APIRouter, Inject, authenticated, gate

from app.features.sessions.presentation import errors


@authenticated(error=login_required)
async def signed_in(
    connection: HTTPConnection,
    auth: Inject[AuthenticationService],
) -> CurrentUser:
    return await auth.authenticate(extract_token(connection))


@gate(requires=signed_in, raises=[errors.not_found, errors.access_denied])
async def accessible_session(
    session_id: UUID,
    user: Inject[CurrentUser],
    sessions: Inject[SessionAccess],
) -> bool:
    await sessions.require_access(session_id, user.id)
    return True


session = APIRouter(prefix="/{session_id}", requires=accessible_session)


@session.post("/star")
async def star(session_id: UUID, sessions: Inject[Sessions]) -> SessionResponse:
    return await sessions.star(session_id)


@session.post("/finish", raises=[errors.invalid_phase])
async def finish(session_id: UUID, sessions: Inject[Sessions]) -> SessionResponse:
    return await sessions.finish(session_id)
```

When the same user acts throughout a request, take `current_user: CurrentUser` in
the service constructor and register the service at `Scope.REQUEST`. Keep
the target session explicit. See the reference service's
[task routes](../examples/reference-service/src/app/features/tasks/presentation/router.py)
and [ownership checks](../examples/reference-service/src/app/features/tasks/application/service.py).

- Raise the declared 401 exception for invalid credentials. Return a standalone
  value with a concrete class annotation. Remove any Dishka provider for that
  identity. The same instance is available throughout the request, including
  [SSE admission and the generator](23-checks-and-diagnostics.md#http-and-sse-endpoint-dependency-preflight).
- Both operations inherit the 401 and the gate's 403 and 404 responses.
  Only `finish` declares `invalid_phase`. Keep list and create routes on the
  collection router outside this gate.
- Only `True` grants access. For predicates that return `False`, set
  `denied=errors.access_denied` to replace the default `forbidden` problem.
  Use `raises=` for exceptions thrown by the check.
- Use `APIRouter(requires=signed_in)` to protect all included operations.
  Operation gates add checks. All gates in `requires=[first, second]` must pass.
  Keep public routes on a separate router. Raw Starlette routes cannot run gates.
- To end a WebSocket when a login expires, set
  `expires_at=lambda login: login.expires_at` on `@authenticated`.
  Return [Unix seconds](integrations/websockets/03-connections-and-events.md#authentication-and-credential-expiry).
  Keep credential validation in the authenticator for HTTP and WebSockets.
- For token renewal, use a separate authenticator on a public router.
  See [Bearer authentication](../examples/reference-service/src/app/authentication/presentation/gates.py)
  and [WebSocket gates](20-routers.md#protect-websocket-operations).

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
`router_factory=lambda: APIRouter(prefix="/api/v1", requires=signed_in)`.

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

Declare what each feature contributes in `FeatureIntegrations`. Configure shared
services once in `AppIntegrations`.

```python
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations
from fastapi_canon.integrations.mcp import Mcp, McpMount
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry

projects = Feature(
    name="projects",
    routers=[router],
    integrations=FeatureIntegrations(
        mcp=[McpMount(server=projects_mcp, namespace="projects")],
        instrumentation=[Instrumentation(port=ProjectRepository)],
    ),
)
app = Composition(
    features=[projects],
    integrations=AppIntegrations(mcp=Mcp(path="/mcp"), telemetry=Telemetry()),
).build(FastAPI())
```

[Database](09-database.md), [telemetry](10-observability.md) and [MCP](12-mcp.md)
require explicit configuration. A missing integration fails at build time.
[WebRTC](11-webrtc.md) supplies defaults when a feature contributes an endpoint.

Use `FeatureIntegrations(custom=[part])` and `AppIntegrations(custom=[service])`
for your own integrations. If your `Integration` takes no arguments, set
`auto_enable: ClassVar[bool] = True` on the class to let Canon create a
default instance when a feature contributes a part. All features share
that instance. An explicit configuration takes precedence.

If it adds routes, apply the `prefix` and `dependencies` of
`context.root_router` to keep them behind the shared gates.

## Overriding providers in tests

```python
def test_lists_projects() -> None:
    app = composition.override(FakeProjectProvider).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/projects").json() == []
```

Overrides replace bindings from features or an integration's `providers()`.
Use a Dishka decorator in `final_providers()` to wrap an effective binding.
Rebinding an existing dependency in this phase fails preflight.

## Testing selected features

```python
app = composition.for_test(
    features=["watchlist"],
    integrations=AppIntegrations(
        database=test_database, telemetry=Telemetry.disabled()
    ),
).build(FastAPI())
```

Named features contribute their routes, lifespans, checks and parts for enabled
integrations. Every feature contributes its providers, errors and exception
handlers. Omit `integrations=` to inherit settings, pass `AppIntegrations(...)` to
replace them, or use `AppIntegrations()` to disable all integrations.

Unknown names fail immediately and missing providers fail at build.
Combine it with `.override(...)`; the original composition stays unchanged.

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
