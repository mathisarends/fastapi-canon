# 5. Composition

Grow from one router to an application: features bundle routes, services and
startup code, and `Composition` assembles them into one FastAPI app.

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

## Feature lifespans

Start and stop background work with the feature that owns it:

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

In 0.38.0, use `requires=` to protect HTTP routes and SSE admission.
Register a request-scoped Dishka provider for your `Account` in one feature.
It verifies the credentials and returns the account or raises `LoginRequired`.
Share the same gate across features.

```python
from fastapi_canon import APIRouter, Error, Inject, authenticated, gate

login_required = Error(LoginRequired, status=401, code="login_required")
signed_in = authenticated(Account, error=login_required)


@gate(requires=signed_in)
async def project_admin(
    project_id: int, user: Inject[Account], roles: Inject[Roles]
) -> bool:
    return await roles.is_admin(user.id, project_id)


projects = APIRouter(prefix="/projects", requires=signed_in)


@projects.get("/{project_id}/settings", requires=project_admin)
async def settings(project_id: int, store: Inject[ProjectStore]) -> Settings:
    return await store.settings(project_id)
```

- Router gates also protect included routes and handlers without a user argument.
  Operation gates add checks. All gates in `requires=[first, second]` must pass.
  Use FastAPI operations on protected routers. Raw Starlette routes cannot run gates.
- A sync or async predicate grants access only on `True`. Use path parameters
  available at the declaration site and explicit dependencies. Canon documents
  the inherited 401 and the gate's 403 (`forbidden`). To customize the 403,
  pass `denied=` with an `Error` whose exception takes no arguments.
- For token renewal, use a separate `authenticated(RefreshingUser, error=login_required)`
  on a route outside the access-protected router. Your provider owns credential
  extraction and verification. Declare the OpenAPI security scheme separately.
- Put WebSockets on a separate router with a
  [connection policy](20-routers.md#share-websocket-connection-policy).

### Permissions (unreleased)

Use the permissions on the verified account to protect an operation.

```python
from enum import StrEnum
from uuid import UUID


class Notes(StrEnum):
    READ = "notes:read"
    DELETE = "notes:delete"


signed_in = authenticated(
    Account, error=login_required, permissions=lambda account: account.permissions
)
notes = APIRouter(prefix="/notes")


@notes.delete("/{note_id}", requires=signed_in.permission(Notes.DELETE))
async def delete(note_id: UUID, service: Inject[NoteService]) -> None:
    await service.delete(note_id)
```

Return a collection of strings or `StrEnum` members from the synchronous
callback. Canon reads it once per request when a permission is needed.
Missing credentials still use your 401. A missing exact match returns 403.
Use `@gate(requires=signed_in.permission(Notes.DELETE))` to check ownership too.

OpenAPI lists required values in `x-permissions`. Passing a `StrEnum` member
publishes the whole enum for both [app SDKs](06-codegen.md#permissions-unreleased).
Use a plain string for a check without an enum export.

## Router policies

Share authentication and its errors across routers:

```python
from fastapi_canon import RouterPolicy

protected = RouterPolicy(
    dependencies=[Depends(require_user)],
    raises=[authentication_required, forbidden],
)

projects = APIRouter(prefix="/projects", policy=protected)
health = APIRouter(prefix="/health")  # stays public
```

A policy applies to its router and everything that router includes.

## A shared prefix

In 0.38.0, set `prefix=` once for all features. Import each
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
`router_factory=lambda: APIRouter(prefix="/api/v1", policy=protected)`.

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

Optional integrations are enabled once on the composition; features contribute
parts to them:

```python
projects = Feature(
    name="projects",
    routers=[router],
    integrations=[
        McpMount(server=projects_mcp, namespace="projects"),
        instrument(ProjectRepository),
    ],
)
app = Composition(
    features=[projects],
    integrations=[Mcp(path="/mcp"), Telemetry()],
).build(FastAPI())
```

A part without its integration fails at build time, so a feature can never open
an MCP endpoint on its own. See [database](09-database.md),
[observability](10-observability.md) and [MCP](12-mcp.md).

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
    integrations=[test_database, Telemetry.disabled()],
).build(FastAPI())
```

Named features contribute their routes, lifespans, checks and parts for enabled
integrations. Every feature contributes its providers, errors and exception
handlers. `integrations=` replaces the enabled integrations. Unknown names fail
immediately and missing providers fail at build.
Combine it with `.override(...)`; the original composition stays unchanged.

## Outside the app

Scripts, workers and CLI commands can open the provider graph independently of
HTTP routing. Put error definitions needed by a worker in its features.

```python
async with composition.container() as container:
    async with container(scope=Scope.REQUEST) as scoped:
        await (await scoped.get(SeedAdmin))(email, password)
```

## Check before you deploy

```console
fastapi-canon check composition --app app.main:app
```

Reports missing providers, conflicting errors and undocumented responses. See
[checks and diagnostics](23-checks-and-diagnostics.md).

Runnable: [feature showcase](../examples/showcase/README.md).

---

Previous: [4. WebSockets](04-websockets.md) · [Learning path](README.md) · Next: [6. Client generation](06-codegen.md)
