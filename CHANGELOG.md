# Changelog

All notable changes to `fastapi-canon` are documented in this file.

## Unreleased

### Fixed

- `check errors` analyzes `store: Inject[Store]` as `Disk` when
  `provide(Disk, provides=Store)` is its only binding. It no longer reports errors of
  other subclasses. Remove errors you declared in `raises=` only for those.
- `check errors` reads the binding of a provider method that yields its value and returns
  `AsyncIterable[Store]` or `Iterable[Store]`. Declare newly reported failures in
  `raises=`.

## 0.57.0 - 2027-01-02

### Breaking changes

Structure checks now apply `injection/manual-service-construction` and
`injection/prefer-inject` to gates and background handlers too. If these
rules are enabled, register services with a provider and receive them
through `Inject[T]` in those handlers.

With `injection` or `ALL` selected, move `*Repository` dependencies and construction
from handlers into application services (`injection/direct-repository-access`,
error). Review handlers injecting multiple distinct application services
(`injection/excess-application-services`, warning). Group related operations
in one use case. Keep presentation dependencies separate.

With `routing` or `ALL` selected, `routing/service-orchestration` warns when
one application call supplies data or a condition for another in a handler.
Move that workflow into an application service. Direct calls on injected
instances and method calls are checked alike.

Pass the service identity to `Application` as keywords. Both
`version=` and `environment=` need a `name=`. `Worker` still takes a name or a `Service`.

| Replace | With |
| --- | --- |
| `Application("shop-api")` or `Application(service="shop-api")` | `Application(name="shop-api")` |
| `Application(Service(name="shop-api", version="2.1"))` | `Application(name="shop-api", version="2.1")` |

When reading `Feature.lifespan`,
handle a tuple for lists of hooks alongside a single callable or `None`.
Keep existing async context managers or remove `@asynccontextmanager` and
omit `yield` for startup-only functions.

Install `fastapi-canon[logging]` for `Logging()`, `log_context`, `UvicornConfig`
and `uvicorn_config`. If you relied on Canon to install `structlog` for your
own code, declare it directly. HTTP access logs
with `AccessLog()` still work with the base installation.

`McpMount` inherits
`Application(requires=...)`. Set `McpMount(requires=public, ...)` to keep a mount
outside Canon gates. Keep `Mcp(auth=...)` for endpoint authentication.
Replace argument-dependent gates with request-based gates on the mount, or
declare the operations on `router.mcp`. Disable background tasks on gated mounts.

With `require-gates = true`, open operations in code. `requires=public` on an
operation, a router or an `McpMount` satisfies the check. Remove
`public-mcp-operations` and keep only routes added on the FastAPI app under
`public-operations`. `GatePolicy` loses `public_mcp_operations`.

| Replace | With |
| --- | --- |
| `public-operations = ["health.live"]` | `Router(namespace="health", requires=public)` |
| `public-mcp-operations = ["catalog_search"]` | `@router.mcp.tool(requires=public)` |
| `public-mcp-operations = ["mount:help"]` | `McpMount(..., requires=public)` |

Allow `mounts` on each MCP endpoint and `public` on each operation and mount in
inspect JSON. `inspect` prints `gates: public` for them.

Configure `Settings` in the class
body. Class keywords such as `class AppSettings(Settings, env_file=".env")` now raise
`ConfigurationError`. Write `model_config = SettingsConfigDict(env_file=".env")` instead.

An included router adds its namespace to the parent's, as it does with
the prefix. Below `Router(namespace="tasks", include=[admin])`,
`Router(namespace="admin")` publishes `tasks.admin.*` and a router without a
namespace publishes `tasks.*`. This applies to HTTP, SSE, WebSocket, WebRTC and MCP
names. Drop the parent's part from each child, so `Router(namespace="tasks.admin")`
becomes `Router(namespace="admin")`. To keep a child's names, list it in
`Feature(routers=[...])` or include it in a router without a namespace. Routes with
`operation_id=` keep their name. Build a second router to include the same operations
below another namespace. Re-export contracts and regenerate clients.

Regenerate TypeScript clients. Use [camelCase](docs/concepts.md#contracts) for
WebSocket model fields (`sessionId` for `session_id`) and each segment of `operation-names`
(`projectTools.byId` for `project_tools.by_id`). Update imports from renamed
namespaces and choose distinct aliases if names now collide. Keep existing wire names.

Prefix TypeScript members matching `Object.prototype` methods with `_`, for
example `_toString` for `to_string`.
Use `pointXY` for `point_x_y` in nullable and combined schemas. Resolve nested
`allOf` field collisions and use `operation-names` to rename root namespaces
that shadow `createClient`, `problemFrom` or `isHttpError`.

Regenerate TypeScript app SDKs and replace `problemCodes.projectMissing` with
`ProblemCode.PROJECT_MISSING`. Rename
generated models called `ProblemCode` or `IssueCode` with `model-names`. The `code` of a
`ValidationIssue` is now an `IssueCode`, so remove comparisons with codes Canon never
reports.

In TypeScript app SDKs, `api.projects.create.problemFrom(error)` now also returns
rejected inputs. Add a
`ProblemCode.VALIDATION_ERROR` case to exhaustive switches, and check `problem.code`
before you read fields of a declared problem. Rename generated models that collide with
`InputIssue`, `ValidationProblem` or an operation's `CreateField` and `CreateProblem`.

Regenerate clients before you deploy the server. Validation issues
can now contain `limit` and `exclusive`, which older Python SDKs reject with a
`ProtocolError`. Review each `PydanticCustomError` without a context: clients now
receive its text instead of `Invalid value`.

`routing/pydantic-return-model` accepts subclasses of non-JSON responses such as
`class CsvResponse(Response)`. Remove `per-file-ignores` entries that only covered
them, because unused entries fail `check structure`.

With `routing` or `ALL` in `check structure`, `routing/undeclared-extra-fields` warns
about models in an HTTP request body that leave `extra` unset, including the models
in their fields. Set `model_config = ConfigDict(extra="forbid")` on the model or its
base class to answer a misspelled field with 422. Set `extra="ignore"` for payloads
you do not control.

`injection/prefer-static-provider` also reports
factories that pass dependencies by keyword, with generic types or to `module.Class`.
Replace each reported method with the registration in the message. The rule covers
Smelt's `dishka/redundant-provider`, so remove that rule and its pack.

`check errors` now follows the gate in
`Application(requires=...)` for HTTP, SSE, WebSocket, WebRTC and MCP
operations without their own `requires=`. A `Router(websocket=...)` connection
takes it unless the router or its `WebSocket` declares `requires=`. Add each
reported exception to the gate, for example
`@gate(raises=[errors.LOGIN_UNAVAILABLE])`.

`check errors` now reports `CAN003` for callbacks and registry entries it used to skip, and
may find new `CAN001` and `CAN002` behind `model_validate()` and `dict[str, type[Driver]]`.
With `require-complete`, follow the repairs:
annotate receivers and class registries, and call functions from a registry directly.

`check errors` now follows overrides in subclasses when the receiver is typed as the
base class, and resolves fields assigned as a tuple, `ContextVar[T].get()`, `type[T]`
annotations and type parameters that a subclass supplies, as in
`class DiskCache(Cache[Disk])`. Objects you construct, as in `disk = Disk()`, keep their
exact class. Declare newly reported failures in `raises=` and remove reviews that are now
stale.

`settings export` now comments out optional variables.
Export your template again. If you copy it to `.env`, uncomment the variables you want to
set. Delete copied defaults from existing `.env` files to follow the defaults in code.

Move `outer_middleware=[...]` entries to the front of
`middleware=` and remove the argument.
`middleware=` now wraps FastAPI's full stack: its entries also see 500 and app-wide
413 responses, and `app.add_middleware()` runs inside them. Use
`app.add_middleware()` for a middleware that must stay inside FastAPI's error
handling.

`ref(Settings).field` in `middleware=` now needs an APP provider for the settings
class. Pass it as the argument or inside a list, tuple, set or dict. `Application`
rejects references held by other objects, such as `backend=TokenBackend(settings.secret)`.
Inject the settings into the middleware with `Inject[AppSettings]` instead.

`check structure` treats each package in `platform/` beside `features/` as a slice
for shared technical code. Give it the layers of a feature. A slice that registers
providers or routers also needs a `feature.py` with its `Feature` on the `Application`.

```text
app/
  features/decks/
  platform/streams/   feature.py, application/ports.py, infrastructure/redis.py
```

| Importing code | Import from a platform slice |
| --- | --- |
| Any layer that may use `application` | `from app.platform.streams.application import Streams` |
| `infrastructure` and `feature.py` | `from app.platform.database.infrastructure import EntityRow` |

List shared names in `__all__`. Move code that imports a feature out of
`platform/`, reported as `architecture/platform-import`. Rename a `platform/` folder
that holds something else.

`architecture/unsliced-import` reports a feature or platform slice that imports
application code outside `features/` and `platform/`, such as `app/shared` or
`app/env.py`. Move the code into the feature that uses it, or into a platform slice
when several slices share it. Only the composition root stays outside.

```python
# app/platform/environment/application/environment.py
class Environment(BaseModel):
    production: bool = False


# app/platform/environment/infrastructure/settings.py
class EnvironmentSettings(Settings, Environment):
    pass


# app/platform/environment/infrastructure/provider.py
class EnvironmentProvider(Provider):
    @provide(scope=Scope.APP)
    def environment(self) -> AnyOf[EnvironmentSettings, Environment]:
        return EnvironmentSettings()


# app/features/decks/presentation/errors.py
from app.platform.api.presentation import CONFLICT
```

| Code outside slices | Replace with |
| --- | --- |
| Settings that several slices read | Inject `Environment` from `application` |
| A settings base class | Export it from `infrastructure` of a platform slice |
| Shared error mappings | Import each one in the feature's `presentation/errors.py` |

Canon now rejects bound settings that would skip startup validation.
Change the base of each bound `pydantic_settings.BaseSettings` class to
`fastapi_canon.integrations.settings.Settings`. For a class you cannot edit, bind
`class VendorEnvironment(Settings, VendorSettings)` in the same way as below. If
another settings class reads the same variable, declare the field again in the
subclass with the same type, default and alias.
Where a provider returns a `Settings` class under its base class, declare both
types with Dishka's `AnyOf` and supply the values before startup. Canon looks for the
`Settings` class in the code of the provider. Providers that return fixed values
without using it stay valid.

| Replace | With |
| --- | --- |
| `def settings(self) -> LeaseSettings` | `def settings(self) -> AnyOf[EnvironmentLeaseSettings, LeaseSettings]` |

An MCP operation on a handler that is also an HTTP or SSE route takes the errors written
in the route's `raises=`. A tool that left them out now answers with the declared
error instead of `internal_error`. It keeps its own `requires=` and does not take
errors from the route's gates. `inspect_app()` lists these errors with the origin `route`.

```python
@router.post("/jobs", raises=[errors.INVALID, errors.MISSING])
@mcp.tool()
async def create(job: NewJob) -> Job: ...
```

`redundancy/transport-raises` reports each error that an MCP operation repeats from
its route, also behind a shared tuple. Remove it from `@mcp.tool`.

`routing/prefer-decorator` warns about handlers registered by a call on a Canon
router. `routing` and `ALL` select it. Put the decorator above the handler.

| Replace | With |
| --- | --- |
| `router.post("/jobs")(create)` | `@router.post("/jobs")` above `create` |
| `mcp.tool()(create)` | `@mcp.tool()` above `create` |
| `router.add_api_route("/jobs", create)` | `@router.get("/jobs")` above `create` |

### Added

- Name other packages for shared technical slices with `platform = ["app.shared"]`
  under `[checks.structure]`.
- `settings export` keeps one dotenv template for your API and workers up to date. Run it
  without arguments to replace the configured file. In CI, `--check` exits 1 on drift and
  `--diff` shows it. `targets` defaults to `app` and `workers`. Each target names an
  `Application`, a `Worker` or a FastAPI app built from one.

  ```toml
  [settings]
  targets = ["app:application", "app:worker"]
  output = ".env.example"
  ```
- TypeScript app SDKs export `ProblemCode` and `IssueCode` as values and types. Use
  `Record<IssueCode, string>` to find missing translations while compiling.
- `.problemFrom()` in TypeScript app SDKs maps validation errors of HTTP, SSE and
  WebSocket calls to typed input fields such as `members.0.firstName`.
- Validation issues name the missed `limit` and carry the text of your
  `PydanticCustomError` on every transport.
- Generate TanStack Query options beside the TypeScript
  SDK with `tanstack-query = true`. `createQueryOptions(api)` returns `queries`,
  `mutations` and `keys` from `@example/api/query`.
- Set `reference-roots` under
  `[checks.structure]` to resolve models from shared packages without checking them.
- `Logging` and `Database` read options from
  `ref(Settings).field` at startup, so
  `settings export` and `check()` need no values. `Database(url=...)` accepts `SecretStr`.
- Set `external = ["gi"]` under `[checks.errors]`, or pass `--external gi`, for packages
  that are missing where `check errors` runs. Their calls resolve as library calls.
- `settings check` lists the settings classes it validated.

### Fixed

- CLI commands name the replacement when an application still passes a removed
  `Application` argument or `Settings` class keyword.
- `middleware=` resolves `ref(Settings).field` at startup, as in
  `Middleware(CORSMiddleware, allow_origins=[settings.frontend_url])`. The reference
  used to reach the middleware unresolved.
- `routing/pydantic-return-model` names the type it cannot resolve instead of asking
  for a Pydantic model, and suggests `status_code=204` for handlers that return `None`.
- `check errors` accepts `requires=public`, so applications with public routes can pass
  `--require-complete`.
- `check errors --require-complete` passes for import roots that declare a `Worker` and
  no operations.
- `settings export` shows the defaults of enums, literals, paths, URLs, collections and
  optional types, and lists the allowed values. URLs with a password stay hidden, and so do
  collections and models that `NoDecode` or `enable_decoding=False` keeps from being read
  as JSON.
- `for_test(features=[...])` no longer requires settings that the selected features do
  not use.
- Startup and `settings check` list every invalid settings class with its variable,
  unknown key or error type. Name a failed model validator with
  `PydanticCustomError("relay_incomplete", ...)`.

## 0.56.0 - 2027-01-01

### Breaking changes

Register [Canon settings](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/05-composition.md#fail-fast-on-settings) with
cached `Scope.APP` providers. Applications, workers and standalone containers
now resolve them before lifespans, even when no route uses them. Supply required
values before startup and remove lifespans used only to load settings.
Use distinct environment names for conflicting fields. Move request-specific
values to a separate model.

With `routing` or `ALL` in `check structure`, missing parameter and return
annotations on Canon handlers now default to errors. Give every parameter a
concrete type instead of `Any`. Write `-> None` for empty responses, including 204.

The `routing/pydantic-return-model` rule defaults to an error. For HTTP JSON
handlers, return and annotate a
[Pydantic model or a list of models](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/25-structure.md#select-rules)
such as `Job` or `list[Job]`, even with
`response_model=`. For a missing resource, declare a 404 and raise the mapped
exception instead of returning `None`.

With `architecture` or `ALL` in `check structure`, replace cross-feature imports
such as `from app.features.jobs import Job` with `from app.features.jobs.domain import Job`.
Re-export shared names in `domain`, `application` or `presentation` package initializers
and list them in a literal `__all__` list or tuple. Follow the
[layer rules](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/25-structure.md#grow-a-feature) for re-exports too.

With `layout` or `ALL`, empty each feature's root `__init__.py`. Move implementation
out of nested initializers, leaving only imports and `__all__`.
`layout/package-initializer` now defaults to an error.

Remove `exception_handlers=` from `Feature`. Define an [error mapping](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/02-errors.md)
such as `BUSY = Unavailable(Busy)` and declare `raises=[BUSY]` on affected routes.
To preserve a custom response, call `app.add_exception_handler(Busy, busy)`
before `application.build(app)` instead. Remove references to the `handlers`
check and `canon.handlers.E001` from CI.

Run `fastapi-canon check errors src --fail-on warning --require-complete` for
generic services such as `Inject[Calls[PhoneCall]]`. Calls through typed method
parameters can now reveal exceptions behind a previous `CAN003`. Map newly
reported exceptions and add missing declarations to `raises=`.
If you override `SourceIndex.environment`, accept and forward the optional
`type_arguments` keyword.

Rerun `fastapi-canon check errors`. More operations are now analyzed completely: add
missing errors to `raises=`, remove unused ones and delete stale reviewed entries.

With `ALL` in `check structure`, install `fastapi-canon[settings]` and replace
`pydantic_settings.BaseSettings` with `fastapi_canon.integrations.settings.Settings`
as the base for application settings. Keep existing `SettingsConfigDict` options.

With `errors` or `ALL` in `check structure`, rename presentation mappings such as
`NOT_FOUND_ERROR` to `NOT_FOUND`. Replace direct imports with `from . import errors`
and use `raises=[errors.NOT_FOUND]`. Keep the published error code unchanged.

The same selection includes `errors/prefer-error-preset`. Replace matching
`Error` calls with presets from `fastapi_canon.error`. For example, use
`NotFound(JobMissing, code="missing_job")` for 404 or `Conflict(JobTaken)`
for 409. Keep published codes and omit `status=`. Keep `Error` for options
such as `openapi_headers=` that presets do not support.

When selecting `routing` or `ALL` in `check structure`, bind `mcp = router.mcp`
and use `@mcp.tool()`, `@mcp.prompt()` and `@mcp.resource(uri)`. Check these
handlers for missing annotations and repeated gates or errors.

The same selection includes `routing/prefer-buffered-body` and
`routing/undocumented-response-header`. If a handler only joins a size-limited
stream, replace `Annotated[AsyncIterator[bytes], BinaryBody("video/webm")]` with
`Annotated[bytes, BinaryBody("video/webm")]` and remove the join. Declare headers
that the handler sends, for example
`CanonResponse.binary("video/mp4", headers=["Content-Disposition"])`. Then export
the contract again.

With `redundancy` or `ALL`, omit `response_class=` when it repeats the default.
Omit `operation_id=` when it repeats the derived name, including on routers
without a namespace. Keep IDs that intentionally pin public names.

The same selection finds errors that every operation of a router declares. Move
them to `Router(raises=[errors.UNAVAILABLE])`. When at least three paths all start
with the same segments, move those to `Router(prefix="/jobs")` and keep `""` or
`"/{job_id}"` on the operations. Both moves preserve the exported contracts.

Repeated gates and errors are now also found in named tuples and lists, such as
`raises=COMMON` or `raises=[*COMMON]`. Drop entries that the router already declares.

`redundancy` and `ALL` also find two or more errors written out again on another
transport of one handler or on three handlers of one router. Bind them to a tuple like
`_CREATE_ERRORS = (errors.INVALID, errors.MISSING)` and use `raises=_CREATE_ERRORS`.

HTTP access logs now default to `ERROR` for completed 5xx responses. If Canon or
the server already logs the exception, the access record uses at most `WARNING`,
even with `server_error="ERROR"`. Remove that setting if you added it for 0.55.
To alert on unhandled exceptions by level, watch `uvicorn.error` and
`fastapi_canon.error.handlers`. To keep the previous default, set
`Logging(requests=RequestLogging(server_error="INFO"))`.

Replace the pre-commit hook ID `fastapi-canon-structure` with `fastapi-canon-check`.
It also runs the `[checks.errors]` section. Remove `args` and set options such as
`require-complete = true` in the [configuration](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/25-structure.md#run-at-commit-time).
Only `--config` is still accepted.

Replace `Depends` in the parameters of `@router.ws.method()`, `@router.ws.stream()` and
typed `@router.socket()` handlers. It never ran, and clients could send the value
themselves. These handlers are now rejected. Return the value from a gate instead:

```python
@tasks.ws.method(requires=signed_in)
async def count(user: Inject[CurrentUser]) -> int: ...
```

`canon.mcp.W001` now also reports `McpMount` servers that bypass `requires=` on the
application or on a router of the same feature. Pass `Mcp(auth=...)` if you run
`check composition --fail-on warning`.

### Added

- Check raised errors [at commit time](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/25-structure.md#run-at-commit-time). The
  hook analyzes only functions affected by a change.
- Run all configured checks that never import the application with
  `fastapi-canon check --static`. Repeat `check --config` for several projects.
- Fail `check composition` when an operation has no gate with
  [`require-gates = true`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/23-checks-and-diagnostics.md#require-access-gates).
  List intentional exceptions under `public-operations` and `public-mcp-operations`.
- Protect every operation without `requires=` with
  [`Application(requires=signed_in)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/15-authentication.md#protect-every-operation-by-default).
  Open one with `requires=public`.
- Warn on stderr when `fastapi-canon.toml` is used by default while `pyproject.toml`
  also has `[tool.fastapi-canon]`. Keep the settings in one file.

### Fixed

- `check errors` respects handlers around loops over local generators and
  generators wrapped in `contextlib.aclosing()` or `contextlib.closing()`.
- `check errors` no longer marks operations as incomplete because of dynamic
  declarations in unrelated modules. Large projects finish in about half the time.
- The pre-commit hook rechecks only modules affected by a change. A first check of
  more than ten seconds no longer starts over.

## 0.55.0 - 2026-12-31

### Breaking changes

Rename any `fastapi_canon.commands` entry point named `rules` and update its
invocations. To keep CI source-only, run `check structure` and `check errors`
explicitly when the configuration also defines `[checks.composition]`.

Check every `features` entry in `[checks.structure]` against the configured
`roots`. Correct or remove parent packages with no Python modules below them.
They now fail configuration validation even when selecting only `composition`.

Import built-ins from `fastapi_canon.integrations.<name>`. Use `database`,
`logging` (including helpers from `fastapi_canon.logging`), `opentelemetry`,
`mcp`, `webrtc` or `settings`. Move custom integration imports from
`fastapi_canon.integration` to `fastapi_canon.integrations.base`.

Replace `tables=`, `instrumentation=` and `mcp_mounts=` on `Feature`.
Wrap each class in `Instrumentation` and keep existing `McpMount` instances.
Move `database=`, `logging=`, `telemetry=`, `mcp=` and `webrtc=` into the
same list as custom integrations on `Application` or `Worker` where supported.

```python
# Before
tasks = Feature(name="tasks", tables=[TaskRow], instrumentation=[Repository])
app = Application("api", features=[tasks], database=db, telemetry=telemetry)

# After
from fastapi_canon.integrations.database import Tables
from fastapi_canon.integrations.opentelemetry import Instrumentation

tasks = Feature(
    name="tasks",
    integrations=[Tables(TaskRow), Instrumentation(Repository)],
)
app = Application("api", features=[tasks], integrations=[db, telemetry])
```

Replace `request_logging=True` with `AccessLog()` in the list. Omit it when
using `Logging()`. Remove `auto_enable` and register every required integration
explicitly, including `WebRTC()` for `@router.webrtc`. Register each type once,
in the intended order within each phase. Read `application.integrations`
instead of `application.all_integrations` or individual options.

Replace `app.for_test(features=[tasks], database=Database.for_test())` with
`app.for_test(features=[tasks], integrations=[Database.for_test()])`.
Include **every** integration the test needs. Omitting `integrations` inherits
all settings, including the production database. Pass `[]` to disable all.

HTTP access logs now default to `INFO` for completed 5xx responses and `WARNING` for
slow or aborted requests, including 5xx. Aborted requests with
`AccessLog()` also move from `INFO` to `WARNING`.
Uvicorn still logs unhandled exceptions separately at `ERROR`.

Update server-error alerts to match `event == "http.request.completed"` and
`status >= 500`. Track `http.request.aborted` separately. If your log threshold
is above `INFO`, allow access records through.

```python
logs = Logging(level="WARNING", overrides={"fastapi_canon.access": "INFO"})
```

To keep completed 5xx responses at `ERROR`, set
`Logging(requests=RequestLogging(server_error="ERROR"))`. An unhandled exception
can then produce two `ERROR` records. Aborts always use `aborted`.

`CookieAuth` and `ApiKeyHeader` now derive OpenAPI scheme names from the resolved
cookie or header name. Update security references and client configuration, then
regenerate clients. The cookie and header names sent over HTTP stay the same.

| Old scheme | New default |
| --- | --- |
| `CookieAuth_name_sid` | `Sid` |
| `ApiKeyHeader_name_X-Key` | `XKey` |
| `CookieAuth_ref_AuthSettings.2e.access_cookie` | `AccessToken` for cookie `access_token` |

`Application.check()` now reports conflicting OpenAPI security schemes, including
conflicts with FastAPI dependencies. Set distinct `scheme_name=` values before
running checks. Conflicts that depend on resolved settings still fail at build
time. `Bearer()` still uses `HTTPBearer`.

```python
CookieAuth(settings.access_cookie, scheme_name="AccessToken")
ApiKeyHeader("X-Key", scheme_name="ServiceKey")
Bearer(scheme_name="DeviceToken", description="Authenticates registered devices.")
```

### Added

Use [`fastapi-canon check structure`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.55.0/docs/25-structure.md) to check conventions
without importing application code. Choose rules or groups with `select`, exclude
them with `ignore` and list them with `fastapi-canon rules`. Bare `fastapi-canon check`
runs the configured check sections. The composition rules recognize probe routers
registered through `Worker(routers=...)`.

Run the [structure checks at commit time](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.55.0/docs/25-structure.md#run-at-commit-time)
with the `fastapi-canon-structure` pre-commit hook. The Rust launcher reuses a
local Python worker to avoid parsing unchanged files on each commit.

Set HTTP and job levels independently with [`RequestLogging` and `JobLogging`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.55.0/docs/16-logging.md#http-and-job-levels).
Slow 4xx and 5xx responses use the higher of the status and slow levels.
Failed and cancelled jobs keep their own levels regardless of duration.

## 0.54.0 - 2026-12-31

### Breaking changes

Update runtime and code generation dependencies together. Keep the extras your app uses.
Follow the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/24-upgrading.md) and regenerate clients after migrating.

`Composition` is now `Application`, and each `Worker` is its own application.
Move every entry of `workers=[...]` to its own module and give it the features it uses:

```python
# Before
composition = Composition(
    service="shop-api",
    features=[orders, stock],
    logging=logs,
    workers=[Worker("scheduler", background=[dispatch], leadership=lock)],
)
app = composition.build(FastAPI(version="2.1"))
```

```python
# shop/api.py
app = Application(
    Service(name="shop-api", version="2.1"), features=[orders, stock], logging=logs
)

# shop/scheduler.py
dispatch = Background(leadership=lock)
scheduler = Worker(
    "scheduler", features=[orders, stock], background=[dispatch], logging=logs
)
```

```toml
# fastapi-canon.toml
app = "shop.api:app"
workers = ["shop.scheduler:scheduler"]
```

| Replace | With |
| --- | --- |
| `Composition(service="shop-api")` | `Application("shop-api")` |
| `fastapi-canon worker scheduler --app shop.app:app` | `fastapi-canon worker --app shop.scheduler:scheduler` |
| `fastapi-canon run --composition shop.scheduler:scheduler` | `Worker("scheduler", ...)` and `fastapi-canon worker --app shop.scheduler:scheduler` |
| `fastapi-canon check composition --composition shop.app:composition` | `fastapi-canon check composition --app shop.api:app` |
| `Worker(..., leadership=lock)` | `Background(leadership=lock)` on every group that needs one leader |
| `composition.worker("scheduler")` in tests | `running(scheduler)`, or `scheduler.build()` for probes |
| `composition.build(app, grace_seconds=10)` | `Application(..., grace_seconds=10)` |
| `uvicorn shop.app:app` with `app = composition.build(FastAPI())` | `fastapi-canon serve --app shop.api:app`, or keep `.build()` |

For `denied=`, give the exception constructor defaults for all required arguments.
To pass a reason explicitly, declare an error in `raises=` and raise it in the gate.

A worker no longer inherits `logging=`, `database=`, `telemetry=` and `integrations=` from
the API. Pass them to each `Worker`. `JobLogging(exclude_success=[job])` accepts only jobs
of the same process.

Re-export OpenAPI and regenerate clients for routes combining authentication gates.
Send every credential in one security requirement. Choose one of the listed alternatives.

In worker features, remove the `FastAPI` parameter from lifespans. Replace custom
integrations that override `prepare()` with a provider or a lifespan. Move gates whose
values a provider needs from `router_factory=` to the feature's router. A worker check
reports all three.

`Application("shop-api")` sets the OpenAPI title unless you pass your own FastAPI app.
Regenerate clients with `fastapi-canon generate` after the title or version changes.

Replace coroutine functions passed to `leadership=` with an async context manager
that yields the lock loss callback. Move per-group side effects out of `grace_seconds`.
Its callback runs once per startup.

Background groups without `leadership=` run on every instance of a worker. Keep the lock
on groups whose jobs must not run twice. Groups that name the same lock share one term.

List features directly instead of grouping them in a `Bundle`:

| Replace | With |
| --- | --- |
| `Composition(bundles=[Bundle(name="sales", features=[orders])])` | `Application(features=[orders])` |
| `composition.for_test(bundles=["sales"])` | `application.for_test(features=["orders"])` |
| `ContractSelection(bundles=("sales",))` | `ContractSelection(features=("orders",))` |
| `include-bundles = ["sales"]` | `include-features = ["orders"]` |

Then delete `contracts/bundles` and run `fastapi-canon generate`. In custom generators,
read `include_features` instead of `include_bundles` from `TargetConfig`.

Within a gate alternative, use `Depends(..., use_cache=False)` for dependencies that
must run at each check. Regenerate clients for optional fallback headers and queries
declared through type aliases and security schemes declared through `Depends`.

Replace `jobs = Background(settings=Settings)` with `jobs = Background()` and
`settings = ref(Settings)`. Import `ref` from `fastapi_canon`. Replace
`jobs.settings.field` with `settings.field` in job, lease and worker options.
Use `Background` in type annotations instead of `Background[Settings]`.

With `browser | service`, a missing credential now tries the next authentication
gate. Put the preferred method first. Missing credentials never select a public
fallback, even in nested alternatives. Put the public check first if anonymous
access is intentional. Empty and invalid credentials still stop evaluation.

For WebSocket gates under a router prefix such as `/projects/{project_id}`,
send `project_id` only in the connection URL. Remove the duplicate message
argument and regenerate clients with `fastapi-canon generate`.

When combining gates with `&` and `|`, provide each injected value on every
successful path. Override individual gates in alternatives. Return `False`
for a permission fallback. Raised exceptions end the operation.

On MCP tools, replace `annotations={"readOnlyHint": True}` with
`annotations=ToolAnnotations(read_only_hint=True)` from `mcp.types`. On resources,
use `Annotations`. A dict now raises `ConfigurationError` at the decorator.

Match shared gate and handler parameters by type and default. Remove
unused handler parameters supplied by gates. For WebSocket methods,
message streams and MCP tools, pass new gate inputs by name. Supply
connection path values only when connecting. Mark shared handler arguments
from the connection path with `Path()`. Regenerate clients with
`fastapi-canon generate` after changing inputs.

To bind an action with `@permission`, replace the local gate factory with a
boolean predicate accepting the action first. When adopting `Annotated[str, Bearer()]`,
remove manual header parsing from `@authenticated` and keep token verification
in the application. A missing bearer token raises the configured 401 unless
another credential can be tried.

If you used `Inject[BearerToken]` from a Git checkout, switch to
`Annotated[str, Bearer()]` and pass the token directly instead of `token.value`.
Keep the raw string out of logs.

In composed apps, add missing `raises=[...]` on operations, gates or their
parents. Run `fastapi-canon check errors src` to find omissions. A mapping
declared only elsewhere now produces an internal error for HTTP, SSE setup
and WebSocket admission. With unhandled normalization disabled it propagates.
For WebSockets, move `Feature(raises=[...])` to the router or its gates.

For a category with several exceptions, pass it once in `raises=[...]`.
Keep separate mappings for explicit codes. Use `ErrorDeclaration` to annotate
a group or a single mapping. Choose either `data=` or `extensions=` for public
fields and regenerate clients after adding fields or codes.

Categories such as `NotFound` now also drop a trailing `Exception` from inferred
codes. For `NotFound(ProjectMissingException)`, pass
`code="project_missing_exception"` to keep the published code. Otherwise
regenerate clients and handle `project_missing`.

### Added

- Serve an [`Application`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/05-composition.md#features) directly with
  `fastapi-canon serve --app shop.api:app`. Its `Service` sets the OpenAPI title and version.
- Test a [worker](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/13-background.md#check-and-test-every-process) with
  `running(worker)`. A failed listener raises its exception.
- Elect a leader for single [background groups](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/13-background.md#run-one-leader)
  with `Background(leadership=lock)`, also in an `Application`.
- Read [cookies and API keys](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/15-authentication.md#read-a-cookie-or-api-key)
  with `CookieAuth` and `ApiKeyHeader`. Use `ref(Settings).field` for their names.
- Read binary downloads as they arrive with [`.stream()`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/08-file-transfers.md#read-a-download-while-it-arrives)
  on TypeScript operations. Regenerate clients with `fastapi-canon generate`.
- Renew queue claims while a consumer runs with
  [`lease=Lease(renew_run, ttl_seconds=30)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/13-background.md#renew-a-claim).
- Combine [access gates](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/15-authentication.md#bind-an-action) with
  `&` and `|`. Bind an action with `@permission` and read bearer credentials
  with `Annotated[str, Bearer()]`.
- Declare [request inputs](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/15-authentication.md#read-request-inputs)
  on gates for HTTP, SSE, WebSockets and MCP.
- [Group exceptions](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/02-errors.md#group-related-failures) in a single
  error category. Expose typed problem fields with `data=` or `extensions=`.
- Set response headers on [HTTP error categories](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/02-errors.md#add-fields)
  with `headers=`.
- Find [uninstalled routers and features](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/23-checks-and-diagnostics.md#find-forgotten-routers-and-features)
  with `require-installed = ["app.features"]` under `[checks.composition]`.

### Fixed

- Renew late queue claims before starting the handler. A refused renewal cancels
  the claim even when the handler finishes at the same time.
- Preserve initialized dataclass values returned by problem converters.
- Keep HTTP authentication alternatives and OpenAPI security requirements in sync.
  Missing credentials cannot grant anonymous access through a nested fallback.
- Run feature lifespans without parameters in FastAPI applications.
- FastAPI dependencies in gate alternatives can inject values and services
  from the active branch. Skipped gates no longer validate request headers,
  cookies or query parameters.
- Gate alternatives skip unused FastAPI dependencies, accept equivalent request
  fields and expose bearer authentication in OpenAPI.
- Services can consume values from their own gate branch. WebSocket gates
  retain the active connection when resolving those services.
- Typed problem converters preserve validated Pydantic values.
- `require-installed` follows router and feature imports through sibling
  modules in the application package.
- `Inject[T]` in gates and `Depends` functions follows `cache=False` on the
  Dishka provider.
- [WebRTC sessions](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.54.0/docs/11-webrtc.md) reject invalid inputs before they issue
  ICE credentials.

## 0.53.0 - 2026-12-30

### Breaking changes

On Canon routers, replace `@router.get(path, response_class=EventSourceResponse)`
with `@router.sse.get(path)` and use `@router.sse.post(path)` for POST. For both
methods, use `@router.sse.api_route(path, methods=["GET", "POST"])`.

Remove the `EventSourceResponse` import unless you pass a custom subclass.
Omit `response=`, `idempotent=` and `response_model` options on streams.
Keep the generator annotation and existing operation IDs.

Regenerate SSE clients with `fastapi-canon generate`. For endpoints changed
to `Event[T]`, read the payload from `event.data` and metadata from
`event.event` and `event.id`. This includes generic aliases such as
`type Frame[T] = Event[T]`. Keep `AsyncIterator[T]` for payload-only clients.

Run `fastapi-canon check errors src` for typed gate factories. Declare newly
reported failures in `raises=` and remove obsolete `CAN003` reviews.

With OTLP endpoints or `OTEL_*_EXPORTER=otlp`, install
`fastapi-canon[otel-otlp]` and set `Composition(service=...)` for automatic
OTLP/HTTP export. To keep using global providers in those environments,
pass `Telemetry(sdk=SdkProviders())`.

For `Telemetry(sdk=otlp())`, set the collector protocol to `http/protobuf`.
Remove credentials, query strings and fragments from collector URLs and
move credentials to `OTEL_EXPORTER_OTLP_HEADERS`.

Match job outcomes on `fastapi_canon.operations.jobs`. Keep using
`fastapi_canon.operations` for stream and MCP records. Read the traceback
from `exception` on `job.failed` and remove alerts on the duplicate periodic
task, consumer and listener messages. Failures before a run starts still use
`fastapi_canon.composition.background`.

Keep existing route templates in `RequestLogging.exclude_success` or pass
a single installed endpoint or WebSocket declaration. Use
`JobLogging(exclude_success=[poll], slow_ms=2000)` for selected jobs and
remove global logger overrides to keep slow successes visible.

For background options, pass `settings=SettingsType` to `Background` and register
an APP provider before using `jobs.settings.field`. Use `None` to disable a
periodic job. Provide valid settings on every replica. Workers resolve fields
and callables once at startup, before the first leadership election.

When converting an existing mapping to `NotFound(MyError)` or another category,
pass `code=` to preserve any published code that differs from the inferred one.
Run `fastapi-canon check errors src` to check the mappings.

Group HTTP spans by `http.route`. Remove dashboard filters on raw
`url.path` and `url.query`. Set `Telemetry(operation_spans=False)` to
skip background, MCP and native FastAPI operation spans. To keep only native
FastAPI operation spans, import `OperationSpans` from `fastapi_canon.integrations`
and pass `Telemetry(operation_spans=OperationSpans(jobs=False, mcp=False))`.

With MCP spans enabled, filter MCP server spans by `canon.operation.kind` and
`canon.operation.name` instead of FastMCP's concrete resource URIs.

### Added

- Declare [event streams](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.53.0/docs/03-streaming.md) on `router.sse`. Yield
  `Event[T]` to pass event names and IDs to Python and TypeScript clients.
- Run a [standalone composition](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.53.0/docs/13-background.md#run-a-standalone-composition)
  with `fastapi-canon run --composition shop.scheduler:scheduler`. Workers
  can read typed settings and finish current work with `Inject[Shutdown]`.
- Choose [operation spans](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.53.0/docs/10-observability.md#automatic-spans) for
  FastAPI, jobs and MCP independently. Stream spans record how the stream
  ended. Export traces, metrics and logs over OTLP/HTTP.
- Filter [successful requests, connections and jobs](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.53.0/docs/16-logging.md)
  by handler. Set `slow_ms` to keep slow successes visible.
- Map exceptions with [HTTP error categories](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.53.0/docs/02-errors.md#define-an-error)
  such as `NotFound(ProjectMissing)` and `Conflict(NameTaken)`.

### Fixed

- Standalone workers start with tracing or telemetry disabled. Invalid job
  settings fail startup before the first election. Workers still retry
  temporary lock failures.
- Worker probes honor request log exclusions. Job failures produce one
  outcome with a traceback. WebSocket logs share a connection ID across
  middleware and handlers.
- OTLP checks environment settings again when opening the SDK. Explicit
  collector URLs take precedence.
- Generic aliases of `Event[T]` retain their payload schema, event name and ID.
  The error checker follows typed gate factories and SSE registrations.

## 0.52.0 - 2026-12-28

### Breaking changes

A [gate list](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.52.0/docs/15-authentication.md#sign-in-and-check-access) now runs as written.
`requires=[open_session, signed_in]` raises `ConfigurationError` when `open_session`
already requires `signed_in`. Write `requires=[signed_in, open_session]` or
`requires=open_session`.

Read [structured logs](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.52.0/docs/16-logging.md) from stderr. Set
`Logging(stream="stdout")` to keep stdout. Accept `schema_version=1` on JSON
records or set your own version in `Logging(fields=...)`.

Count HTTP requests using `fastapi_canon.access`. Filter `fastapi_canon.operations`
separately for stream, MCP and job outcomes, including `job.completed` after
each successful run. Remove duplicate FastMCP console
configuration. Use `RequestLogging(enabled=False)` to keep request IDs alone.
Set `Telemetry(logs=True)` to keep native OpenTelemetry log collection.
Match server and worker lifecycle records by `service.started`, `service.stopped`,
`service.startup_failed` and `service.shutdown_failed`.

`check errors` now follows calls on lambda parameters and on values matched by a
class pattern. Add the errors it finds to `raises=` and remove entries reported
as `CAN004`.

### Added

- Share one [logging configuration](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.52.0/docs/16-logging.md#share-configuration-across-packages)
  across API services, workers and Python packages. Use `log_context` to isolate
  each job's fields and correlate logs with the active trace.

### Fixed

- `check errors` types a lambda parameter from the `Callable[[T], R]` annotation
  that receives the lambda. `case Timeline() as timeline` types both the capture
  and the matched value.

## 0.51.0 - 2026-12-28

### Breaking changes

Move [database migrations](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.51.0/docs/17-database-migrations.md) to the application.
Replace the `migrations` extra with `alembic` in your migration environment.
Keep your database driver extra. Remove `AlembicMigrations`, `migrations=` and
`check_migrations_on_startup=` from the database configuration.

Keep your revision files and version table. Point Alembic's `script_location`
at the existing directory. Replace the `run_alembic_environment()` stub with
an Alembic environment using the application's URL and full model metadata.
Include any columns you still need to retain.

Replace `run_migrations()`, `installed_database(app).migrations` and Canon's
migration commands with Alembic's API or CLI. Handle Alembic errors instead
of `MigrationError`. Use `fastapi-canon db tables` for ownership inspection
instead of `InstalledDatabase`, `installed_database()` and `Database.resolve()`.

Run `alembic upgrade head` and `alembic check` before starting workers.
Startup no longer checks revisions or missing tables and columns. Review
autogenerated drops explicitly or enforce a policy in `env.py`. Canon's
`--allow-drop-table` and `--allow-drop-column` safeguards are gone.

Keep `Inject[T]` to use the current scope. For a [separate scope](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.51.0/docs/09-database.md#short-scopes-for-workers-and-streams),
import `Scoped` from `fastapi_canon` and replace `Inject[ServiceScope[T]]` with
`Inject[Scoped[T]]`. Change `async with services()` to `async with services.open()`.
Replace direct calls such as `await save(order)` on an injected `Scoped[Save]` with
an explicit block. The transaction finishes when the block exits.

```python
async def process(order: Order, saves: Inject[Scoped[Save]]) -> None:
    async with saves.open() as save:
        await save(order)
```

Remove `McpScope` imports. In [MCP handlers](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.51.0/docs/12-mcp.md#request-scopes),
use the same two injection forms. Outside handlers, replace `McpScope(container)()`
and `await scoped.get(T)` with `async with Scoped(container, T).open() as service:`.
Pass the APP container and rename the `use_case=` constructor argument to `service=`.

Regenerate both SDKs with `fastapi-canon generate`. Keep the root client and
calls such as `api.projects.get(...)`. Import feature types and errors from
`projects_client.projects` in Python or `@example/projects/projects` in
TypeScript. Replace `ProjectsApi` with `ProjectsClient`, `ProjectsGetErrors`
with `GetErrors` and `ProjectsGetProblem` with `GetProblem`. Import shared
types from the nearest common package. Replace imports from `api`, `models`
and transport internals with the [public imports](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.51.0/docs/06-codegen.md#one-python-package).
Reinstall the `codegen` extra to include the Python formatter.
Set `package` to the full Python import path and `output` to its import root.
For operations without declared errors, remove imports of empty `*Errors`
tuples and `*Problem` types. Use `ApiError` in Python or the package-level
`problemFrom(error)` in TypeScript. Build with the generated `tsconfig.json`
or enable `rewriteRelativeImportExtensions` when compiling the sources directly.

Regenerate TypeScript clients with `fastapi-canon generate` for WebSocket
sources that compile with `noUncheckedIndexedAccess`. For WebRTC-only clients,
use an HTTP(S) or WS(S) base URL. Explicit `wss://` URLs now keep TLS.
Replace any other scheme before opening a session.

## 0.50.0 - 2026-12-27

### Breaking changes

For [WebRTC](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.50.0/docs/11-webrtc.md), handle both 1000 and 1001 as clean relay
closures and keep their reasons. After acceptance, check for the declared error
code in the close reason instead of treating every peer exception as
`1011 peer_failure`. End `events()` only on release and signal engine failures
with `ConnectionState.FAILED` or a declared exception.

Include gate execution in the WebRTC `connection_timeout_seconds` budget.
Allow time for gates, ICE credentials, opening upstream connections and
negotiation together. Give the viewer a longer `timeoutMs` to receive the
server's timeout reason.

Re-export `webrtc.json` and regenerate clients with `fastapi-canon generate`.
Unify conflicting gate, ICE provider and peer inputs. Supply required queries,
use `Id.parse(value)` for TypeScript `NewType` IDs, and shorten WebRTC error codes
to at most 123 UTF-8 bytes.

Deploy the server before viewers requesting `canon.webrtc.v1`. After gates pass,
handle declared setup failures by `WebRtcError.code` and `.status`. Other clients
keep HTTP denials. The TypeScript setup timer adds one second to the server budget
by default. Set `timeoutMs` for an explicit total limit.

Python SDKs include WebRTC sessions by default. Install `fastapi-canon` and
`websockets>=15` for those clients or select the other transports explicitly
in `fastapi-canon.toml`. Regenerate and handle `"webrtc"` in credential callbacks.
Replace manual worker connections with
`async with worker.browser.video(open_timeout_seconds=2) as peer:`.

Regenerate TypeScript clients and add `watchVideo()` to any custom
`ViewerSession` implementations. Use `intervalMs`, `stallTimeoutMs` and `signal`
to monitor decoded frames independently of the session.

Import `Send`, `Receive` and `Duplex` from `fastapi_canon.integrations.webrtc`.
In `@router.webrtc`, replace `"sendonly"` with `Send()`, `"recvonly"` with
`Receive()` and `"sendrecv"` with `Duplex()`. Omit inactive media. The directions
describe the server peer. Keep the existing strings in signaling messages.

Regenerate TypeScript clients for browser uploads. Pass live `localTracks` for
each server `recvonly` direction. They are optional for `sendrecv`. Stop local
tracks in application code. Add `senders` to custom sessions. Align the server's
media directions and offerer with the exported contract before connecting.

Keep the single-offer default for peers that require a new connection to restart.
To allow repeated offers, set `renegotiation=True` on the worker, then each relay.
Keep one offerer and finish each round before starting another. Re-export
`webrtc.json` and regenerate both clients. Add `offerer` and `renegotiate` to
custom sessions. Only opted-in browser offerers can call
`renegotiate({ iceRestart: true })`. Otherwise the method is undefined.
Every session greeting now includes `renegotiation`. Add it to tests that compare
the whole message.

`check errors` now follows callbacks defined in nested blocks, clients entered from
annotated factory attributes and values reassigned in branches or loops. Add the
errors it finds to `raises=` and remove entries reported as `CAN004`.

A worker whose startup fails exits with code 3. Update process supervisors that
expect code 1 or 2.

### Added

- `fastapi-canon serve --reload` restarts on source changes. `--ws-ping-interval`,
  `--ws-ping-timeout` and `--timeout-graceful-shutdown` set Uvicorn's timeouts.
- [`fastapi_canon.cli.main([...])`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.50.0/docs/21-public-api.md#commands-and-generated-artifacts)
  runs a command from your own entry point.

### Fixed

- `check errors` follows stored callbacks defined inside `try`, `with`, `if`, loops and
  `match`. A variable keeps its type after branches and loops when every path gives
  the same type. `with self.factory() as client` binds the factory's annotated result,
  and an unannotated `__enter__` that returns `self` binds its manager.
- `fastapi-canon worker` logs a failed startup through the composition's `Logging`
  with masked secrets.
- Commands name the invalid fields when settings fail validation during import.

## 0.49.0 - 2026-12-27

### Breaking changes

`check errors` now checks local helpers and exception unions in `raise helper()`.
It follows return statements for `Exception` or `BaseException`. Add any missing
errors to `raises=`, including all escaping union members. For unresolved returns
(`CAN003`), give the helper a precise return type before running
`fastapi-canon check errors src --require-complete` again.

Regenerate both SDKs with `fastapi-canon generate`. For HTTP, SSE and WebSockets,
replace sign-out checks on status 401 with [`error.renewal == "rejected"`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.49.0/docs/15-authentication.md#credential-renewal)
in Python or `error.renewal === "rejected"` in TypeScript. A callback returning
false declines one request. A successful renewal can leave an unreplayed write's 401 intact.

Catch `TransportError` with code `credentials_renewal_failed` for other callback
errors. Waiting requests fail before sending. WebSockets report `WebSocketConnectError`
on handshake or reconnect. Inspect `__cause__` or `cause` for the callback error.
TypeScript renewal timeouts retain `credentials_renewal_timeout`.

Regenerate Python clients with `fastapi-canon generate`. Serve downloads with a
`Content-Type` declared for the returned status. A missing or unexpected media
type now raises `ProtocolError` before the download opens. Use `error.status`
to inspect the HTTP response status.

Re-export OpenAPI and OpenRPC together and regenerate clients with
`fastapi-canon generate`. Refresh both saved contracts before offline generation.
Reuse one `NewType` per ID across HTTP and WebSocket. Rename distinct IDs that share
a name and resolve model collisions with `model-names`.

TypeScript now requires [typed IDs](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.49.0/docs/26-typescript-client.md#typed-ids) in
dataclass fields (including generic results such as `Page[Task]`), WebSocket calls,
streams and typed socket messages. Pass IDs from results directly or replace raw
values with `TaskId.parse(value)`. JSON values stay unchanged.

If a WebSocket input forbids extra fields and its HTTP counterpart allows them,
reserve the `Input` suffix for the stricter model. Rename any conflicting model.

Background groups are assigned to a process in the composition. Remove `jobs=` from
`Feature(...)` and list each group where it runs:

| Before | Now |
| --- | --- |
| `Feature(jobs=[group])` | `Composition(background=[group])` for the API |
| `composition.worker(name, jobs=[group]).build(FastAPI())` | `Composition(workers=[Worker(name, background=[group])])`, then `composition.worker(name)` |
| `app.include_router(probes)` before `worker.build(app)` | `Worker(name, routers=[probes])` |
| `worker.build(app, grace_seconds=10)` | `Worker(name, grace_seconds=10)` |
| `build(app, jobs=[group])` | `Composition(background=[group])` |
| `build(app, jobs=False)` | `build(app, background=False)` |
| `@background.task()` | `@background.listener()` |

A group that no `background=` lists no longer starts. A feature left out of
`for_test(features=[...])` no longer removes groups. Pass `background=False` to `build()`
in such a test.

Workers without routers serve no OpenAPI schema or documentation pages.
To expose a health endpoint, register its router with `Worker(name, routers=[probes])`.

### Added

- [`fastapi-canon worker NAME`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.50.0/docs/13-background.md#declare-workers) runs a declared
  worker and exits with code 1 after a failed listener. It opens a port only for a worker
  with `routers=`.
- `fastapi-canon serve` serves the application with Uvicorn and logs through the
  composition's `Logging`. Install the `server` extra for it and for workers with routers.
- [`Worker(leadership=...)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.49.0/docs/13-background.md#run-one-leader) runs a worker's groups
  only while your lock is held.
- `Worker(grace_seconds=...)` accepts a callable that reads the value from settings.
- `check composition` and `check_app(app)` report one `workers.NAME` entry per worker.

### Fixed

- `fastapi-canon[server]` includes WebSocket support. If the port is in use,
  `serve` and workers with routers exit before any background jobs run.
- `build(app, background=False)` skips dependency checks for disabled jobs.
  Shutdown logs name the jobs still running when the grace period expires.
- Python client generation points to the target's `model-names` setting when a
  WebSocket namespace conflicts with a model.
- `check errors --reference-root` uses the project's configured roots and checks.
  `check errors` now recognizes dataclass fields that implement protocol properties
  and errors declared by WebRTC gates. It skips startup code under
  `if __name__ == "__main__"` and treats packages in virtual environments as installed.

## 0.48.0 - 2026-12-26

### Breaking changes

Remove `checks=` from `Feature(...)` and drop imports of `FeatureCheck` and
`CheckContext`. Move project rules into [tests with `inspect_app(app)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/23-checks-and-diagnostics.md#test-which-gate-protects-a-path)
and run them in CI. Build and composition checks no longer run those rules.
Remove report filters for `checks.feature` entries and `canon.checks.E001`.

Regenerate both SDKs with `fastapi-canon generate`. Resolve new export collisions
with `operation-names` or `model-names`. For example, `tasks.get` exports
`TasksGetProblem` in TypeScript and `TasksGetErrors` in Python.

TypeScript operations are now callable properties with `problemFrom`. Update
handwritten client doubles to supply that helper. Calls still throw. Handle
`null` from the package helper when a known code has a different problem type,
status or missing required fields.

Give distinct HTTP `NewType` declarations over `int`, `str` or `UUID` unique names.
Reuse the same declaration for the same ID. Re-export OpenAPI and regenerate clients
to pick up `x-canon-brand`, including in aliases such as `type TaskIds = list[TaskId]`.
JSON values stay unchanged.

In the TypeScript SDK, pass IDs from results directly. Replace raw IDs with
[`TaskId.parse(value)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.48.0/docs/26-typescript-client.md#typed-ids) or the corresponding
exported parser. Use ASCII names starting with an uppercase letter. Rename
conflicting declarations or use `model-names` for conflicting models.

Replace `openapi_extra={"x-canon-idempotent": True}` on Canon HTTP routes with
`idempotent=True`. Use a boolean for this operation extension in saved OpenAPI documents.
Re-export contracts and regenerate Python and TypeScript SDKs with
`uv run fastapi-canon generate`. For offline builds, copy the updated contracts before
running `uv run fastapi-canon generate --offline`.

HTTP transport retries default to zero. Set `retry_attempts=2` or `retryAttempts: 2`
on the client for two extra attempts on explicitly idempotent operations.

Remove `[[checks.errors.reviewed]]` entries that accepted a class passed as an argument,
such as `isinstance(value, Home)`. They match no finding now and fail the run as stale.

Worker processes are [FastAPI apps](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.50.0/docs/13-background.md#declare-workers)
derived from the shared composition. Declare every group in `Feature(jobs=[...])` and name
the groups each process runs:

| Replace | With |
| --- | --- |
| `build(app, background=False)` | `build(app, jobs=False)` or `jobs=[capacity_jobs]` |
| `build(app, background=True)` | `build(app)` |
| `build(app, background=BackgroundOptions(grace_seconds=10))` | `build(app, grace_seconds=10)` |
| `asyncio.run(composition.run_background())` | `app = composition.worker("scheduler", jobs=[reaper_jobs]).build(FastAPI())` |
| `python -m backend.scheduler` | `uvicorn backend.scheduler:app` |

A worker runs feature lifespans, which `run_background()` did not. Move loops from a
lifespan into `Feature(jobs=[...])`, so only the named process starts them. A worker keeps
running after its listeners return. Use `composition.run(UseCase)` for work that ends.

- `inspect_app()` and `fastapi-canon inspect` list HTTP and WebSocket routes added on the
  app under a feature named `<application>`. Protect these routes or add their operation IDs
  to your [public operations](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/23-checks-and-diagnostics.md#require-access-gates).
  Filter out this name where you expect declared features only.
- `Composition.build()` rejects `@router.socket`, `@router.stream`, native WebSocket routes
  and WebSocket connection gates that inject a service without a binding
  (`canon.providers.E002`). Register the service on a feature. Native
  `@router.websocket` routes and `Router(dependencies=[...])` on sockets need APP or
  SESSION scope. Move a dependency that needs REQUEST into a gate in `requires=`.
- `operation_by_id()` also finds WebSocket and WebRTC operations. It raises
  `OperationLookupError` when an HTTP and a WebSocket operation share the ID. Look the
  HTTP one up with `operation(endpoint)`.
- `Feature(name="<application>")` raises `FeatureConfigurationError`. Rename the feature.
- `inspect_app()` raises `ErrorConfigurationError` for a route added after `build()` that
  declares an error missing from the catalog. Add its router to a feature before building,
  or declare the error with `Feature(raises=[...])`.
- Every entry in `checks` of `check composition --format json` has a `reason`, a string or
  `null`. Accept the field in strict JSON consumers.
- `fastapi-canon skill install --force` replaces only an installed `fastapi-canon` skill or
  an empty directory. Pass the skill directory itself, for example
  `--destination skills/fastapi-canon`. Move other content away first.
- `name=` on an HTTP or SSE route sets the local operation name, as on other transports.
  `@sessions.get("/", name="list")` in namespace `session` is now `session.list`. Remove
  `name=` or set `operation_id=` to keep an ID. Re-export contracts and regenerate clients.
- `name="List sessions"` on an HTTP or SSE route raises `ConfigurationError`. Use `summary=`
  for a title or `operation_id=` for a whole name.
- `@router.webrtc()` names follow the same rule. Replace non-ASCII names such as `vidéo`,
  or pass `name="video"` when the function has one, then regenerate clients.
- Operations that accept a body under a `max_body_size` limit, or set `max_body_size=`
  themselves, document their 413 problem. Remove `http_statuses=[413]` beside it, re-export
  contracts and regenerate clients.
- `-> None` routes on a Canon `Router` export `{"type": "null"}`. Re-export contracts
  and regenerate clients. Python returns `None`. In TypeScript, await the `Promise<void>`
  and remove comparisons with `null`. It resolves to `undefined`. If a handler returns
  a value other than a `Response`, annotate it with its type to avoid a 500.

In the TypeScript SDK, call the API through the `client` that `onCredentialsExpired`
receives. Regenerate, then replace the outer client in every callback:

```ts
// Before
onCredentialsExpired: ({ signal }) => api.auth.refresh({ signal }),
// After
onCredentialsExpired: ({ client, signal }) => client.auth.refresh({ signal }),
```

- Set `renewalTimeoutMs: null` on `auth` when renewing can take longer than 30 seconds.
- Calls started during a renewal wait for it. Remove a second refresh client or a `fetch`
  that waits.
- When the callback throws, calls now fail with their 401 and the error in `cause`. In
  Python, catch the 401 instead of the error from `on_credentials_expired` and read
  `__cause__`.
- An `ApiError` from a custom `fetch` reaches SSE callers unchanged. Stop unwrapping `cause`.
- `openTimeoutMs` and `idleTimeoutMs` throw `HttpTimeoutError` instead of a `DOMException`
  named `TimeoutError`, and reject values that are not positive.
- Rename models called `HttpTimeoutError` with `model-names`.

Python SDK models take the contract's defaults. Regenerate Python SDKs with
`uv run fastapi-canon generate`, then:

- Replace `if settings.retries is None` with
  `if "retries" not in settings.model_fields_set` to detect a field that was left out.
- Stop passing `None` to a defaulted field that is not nullable. Leave it out.
- Correct a default in an HTTP or SSE model that is not a member of its enum or has
  another JSON type than its schema. Generation now fails and names the field. It does not
  check WebSocket-only models, fields inside an object default, formats or limits.
- Leave out constants that have a default, such as union tags: `Ping(value=3)` sends
  `type`. A received model without that tag is now accepted outside a union.
- Set a field explicitly if a typed socket's server must receive it. `socket.send()` no
  longer sends defaults that you left out.

### Added

- `CheckResult.reason` and `check composition` say why a check is `skipped`.
- `fastapi-canon check errors --fail-on note` and `fail-on = "note"` also fail on CAN004,
  an error in an operation's `raises=` that no path raises.
- `operations` is optional in `[[checks.errors.reviewed]]`. The entry then covers every
  operation whose finding passes through its function.
- `Annotated[bytes, BinaryBody("image/jpeg")]` delivers the whole body. Set `max_body_size=`
  on the route or its router.
- `timeoutMs` on the TypeScript client and on each HTTP call, reported as
  [`HttpTimeoutError`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.48.0/docs/26-typescript-client.md#timeouts).
- `unknown-fields = "keep"` on a Python target keeps undeclared fields in
  [generated models](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.48.0/docs/06-codegen.md#configure).

### Fixed

- `check composition --require-complete` accepts apps with `@router.socket` and
  `@router.stream`.
- The server log shows why a WebSocket connection closed with `internal_error` after a
  failed receive or a result that cannot be serialized.
- `fastapi-canon generate` names the module that a generator could not import.
- Checks that cannot complete name the exception type, for example
  `canon.providers.E003` for an endpoint whose dependencies cannot be read.
- When an app module, attribute or factory fails to load, CLI commands show the missing
  module or name, or Canon's configuration message, and the project-relative path of the
  failing application line.
- Pylint finds the names exported by `fastapi_canon.integrations`. They still load lazily.
- `check errors` no longer treats a class passed as an argument, such as
  `isinstance(value, Home)`, as a constructor call. A class passed to an unknown library
  callable is CAN003 if its constructor can raise. It resolves the result of
  `Callable[..., R]` values and Dishka `alias(source=..., provides=...)`, and its CAN003
  messages show an assignment that repairs an expression receiver.
- `check errors` follows classes and callable instances in `Depends()` and `Security()`.
- `BinaryBody` works inside a `type` alias.
- TypeScript calls started during a credential renewal no longer fail with a false 401.
- Generated clients read credentials again when a renewal finished during the lookup.
- Generated Python calls raise `TransportError` for a malformed base URL and for HTTP
  errors raised by a response hook. Regenerate Python SDKs.

## 0.47.0 - 2026-12-25

### Breaking changes

Follow the [upgrade checklist](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/24-upgrading.md#update-an-application).
Update declarations and [CLI commands](#commands-and-check-reports) first.
Then [regenerate SDKs](#sdk-targets-and-files) and update callers.

#### Routers and features

Move HTTP, WebSocket and MCP operations from `Composition(router_factory=...)` to
`Feature(routers=[...])`. Set `websocket=` on `Composition` for a shared endpoint
or on a feature router for a dedicated connection. Declare methods and message
streams on `router.ws`. Use sequences for `include=` and `raises=`.

| Replace | With |
| --- | --- |
| `router.include_routers(a, b, tags=tags)` | `Router(include=[a, b], tags=tags)`. Nest it in the parent's `include=` for child-only options. |
| `feature.all_routers` and WebSocket mount state | `feature.routers` and exported contracts |
| `Feature(errors=..., mcp=..., background=...)` and its attributes | `raises`, `mcp_mounts` and `jobs`. Keep `Composition(errors=..., mcp=...)` and `build(app, background=...)`. |
| `RouterOptions`, `RouteOptions`, `APIRouteOptions`, `IncludeRouterOptions`, `WebSocketOptions` | Pass keywords directly. In wrappers, declare the accepted parameters or use a local `TypedDict`. |
| `Composition(features=features, overrides=[FakeProvider])` | `Composition(features=features).override(FakeProvider)`. Call `override(*sources)` only when `sources` is nonempty. |
| `@authenticated(error=...)` | `@authenticated(denied=...)`. Keep `Error(error=...)`. |
| `WebSocket(path, connection="dedicated")` | `WebSocket(path, session=True)` |
| `@webrtc(path)` and `Feature(webrtc=[video])` | [`@router.webrtc(path)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/11-webrtc.md) on an async generator yielding one peer. Include its router before composition. Remove duplicate prefixes, gates, errors and sessions. |
| WebRTC group from `Feature.name` | Set `Router(namespace=...)`. Read session `name` from `webrtc.json`. |
| Binary `content_type` and `input_content_type` on `router.stream` and Python endpoints | `media_type` and `input_media_type`. Replace `contentType` and `inputContentType` with `mediaType` and `inputMediaType` in `x-canon-binary-streams` and TypeScript. |

- Call `@gate()`, `@router.ws.method()`, `@router.ws.stream()`, `@router.mcp.tool()`
  and `@router.mcp.prompt()`. Pass options before handlers, e.g.
  `router.mcp.tool(requires=gate)(f)` or `router.ws.method()(handler)`. Replace positional names with `name="read"`.
  Keep resource URIs and socket or stream paths positional.
- Use namespace-relative `name=` for sockets and binary streams or omit it to use
  the function name. Dedicated connections follow paths. HTTP and SSE keep absolute `operation_id=`.
- WebSocket `ServiceScope[T]` and `Scoped[T]` reuse SESSION services. Register
  per-call resources at REQUEST scope.
- Declare global HTTP dependency errors on each affected `Feature(raises=...)`.
  These now appear on all its HTTP operations, including SSE setup. Move narrower
  declarations to routers or handlers. Declare SSE generator errors there too.
- Shorten error codes used as socket or binary stream close reasons to at most
  123 UTF-8 bytes, including codes inherited from parent routers.

#### MCP permissions and endpoints

- Replace operation `auth=` with `requires=` on tools, resources and prompts.
  Gates check calls. All operations stay listed. Keep [`Mcp(auth=...)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/12-mcp.md#authentication)
  for endpoint authentication.
- Include the composition prefix once in client URLs and the public OAuth
  `base_url` or remote `resource_base_url`, e.g. `https://example.org/api/mcp`.
  Remove repeated prefixes from `Mcp(path=...)`. Remove duplicate provider discovery
  routes at the app root. Keep an existing `/.well-known/openid-configuration`
  when the provider supplies separate authorization server metadata.
- Rename `cache_ttl` to `cache_ttl_seconds`. Preserve `cache_scope` and the value.
  Rename operations with duplicate exposed names (`canon.mcp.E004`).
- Catch `DeclaredMcpError` in place of `DeclaredToolError`, `DeclaredResourceError`
  and `DeclaredPromptError`. Parse JSON messages for undeclared errors and invalid
  arguments. Handle explicit 4xx denials as `http_401`, `http_403` or the matching status.

#### Configuration and imports

Update [public imports](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/21-public-api.md).

| Import these names | From |
| --- | --- |
| `Database`, `AlembicMigrations` | `fastapi_canon.integrations` |
| `Logging`, `RequestLogging`, `Redaction`, `Telemetry`, `Instrumentation` | `fastapi_canon.integrations` |
| `Mcp`, `McpMount`, `WebRTC`, `Peer`, `IceServer` | `fastapi_canon.integrations` |
| `WebSocketTestClient`, `InMemorySocketFactory`, `SocketFaults` | `fastapi_canon.testing` |
| `Generator`, `Rendering`, `TargetConfig` from `fastapi_canon.codegen.generators` | `fastapi_canon.codegen` |

- Catch `fastapi_canon.errors.ConfigurationError` in place of `TypeError` for invalid declarations,
  including handlers, dependencies, jobs, streams and WebSocket options.
  Use `ResponseConfigurationError` for `CanonResponse`, `ErrorConfigurationError`
  for errors and catalogs, and `MissingDependencyError` for missing extras.
- Replace `WebSocketSettings` with `fastapi_canon.WebSocket`. Annotate integrations
  with `Database`, `Telemetry`, `Mcp` or `WebRTC` and feature contributions with
  `Instrumentation` or `McpMount`.
- Import `Error` and `export_contracts` from `fastapi_canon`. Replace `ErrorRegistry`
  with `Feature(raises=[...])` and `Composition(errors=ErrorOptions(...))`.
  Read `fastapi_canon.error.installed_catalog(app)` or [`context.errors`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/21-public-api.md#custom-integrations)
  in `Integration.providers(context)`. Replace `contracts.OPENAPI` and `route_exporters` with
  `export_contracts(app).openapi` and `export_contracts(app).documents`.
- Read `Error.error` in place of `Error.exception`. In `ErrorOptions` rename
  `registry_name` to `catalog_name`, `include_validation_error`
  to `include_validation_errors` and `include_unhandled_error` to `include_unhandled_errors`.
- Import `Disconnect` and `InputEnded` from `fastapi_canon.websockets` and other test
  helpers from its `testing` module. Replace `MessageType` with `TextSocket` or `BinarySocket`.
- Use `BindingContext`, `ProtocolBinding` and `SocketBinding` from `fastapi_canon.websockets.codegen.bindings`
  and `str` for names. Replace `bind_sockets` and `load_binding` with target `bindings`.
  Register plugins under `fastapi_canon.websockets.socket_bindings` in place of
  `ENTRY_POINT_GROUP`. Set `accepts_typed_messages` to `False` for raw bindings or
  `True` for TypeScript bindings accepting decoded JSON.

#### Error codes and validation

- Export contracts again. Check inherited `raises=` on WebSocket operations and move
  local errors to their decorators. Update [codes](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/02-errors.md#built-in-errors)
  and problem URIs. Replace `internal_server_error` with `internal_error` and both
  `request_validation_error` and `invalid_params` with `validation_error`.
  Rename conflicting codes. JSON-RPC keeps `-32603` and `-32602`.
- Read `issues` on HTTP, SSE and MCP and `error.data.details.issues` on JSON-RPC.
  Use `path` (wire keys and indices), `code` and `message`. Handle `required`,
  `invalid_format` for dates and times, and `invalid_email`. Remove union branch
  names from path matches, including WebSocket params and MCP tool arguments.
  Drop the union tag even when a sibling field has the same name.
  When constructing `InvalidParamsError` manually, pass the original `params=`
  to distinguish wire aliases from model names.
- Handle `validation_error` for invalid typed messages and `internal_error` for
  socket and binary stream failures. Invalid handshakes return 422 where supported
  or close with `1008` and `validation_error`. To keep a custom `WebSocketRequestValidationError`
  handler, disable `include_validation_errors` and redact rejected values.

#### Logging and telemetry

- Replace `activate_logging(logs, service=service)` with [`logs.activate(service)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/16-logging.md#workers-and-commands)
  in context managers. Pass a name or a `Service`. Replace `MaskSecrets` with `Redaction(...).processor()`
  after `format_exc_info` and before rendering.
- Query `operation` and `outcome` in [access logs](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/16-logging.md#request-logging).
  WebSocket `method` is `WEBSOCKET`. Only HTTP carries `status`. Rename custom
  `operation`, `outcome`, `job_id` and `job_name` fields, including `include_extra`.
- Import `SdkProviders` from `fastapi_canon.integrations.opentelemetry`.
  Move `tracer_provider`, `meter_provider` and `logger_provider` into the instance
  `Telemetry(sdk=SdkProviders(...))`. Read `telemetry.sdk`. Keep `shutdown=` for cleanup
  outside factories. Remove duplicate shutdown in `container()`, `run()` and `run_background()`.
- Replace `websockets.adapters.opentelemetry.OpenTelemetry(...)` with
  `Telemetry(...).websocket_middleware(...)`. Set `tracing`, `metrics` and `sdk` on
  `Telemetry`. Missing providers follow the app. Pass booleans for `connection_spans`,
  `propagate_baggage` and `record_exceptions` and a callable or `None` for `exclude`.

#### Commands and check reports

| Replace | With |
| --- | --- |
| Positional targets and `inspect --factory` | `inspect --app module:app` or `check composition --composition module:composition`. [`--app` overrides `app`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/22-contracts.md#application-target-rules), which takes precedence over `codegen.app`. |
| `[database] target` | `app` for an app or synchronous factory, `database` for a `Database`. Use `db --app` or `db --database`. Select one config for `db`, `inspect` and `contracts export`. |
| `python -m fastapi_canon.checks` | `fastapi-canon check errors` or `python -m fastapi_canon check errors` |
| `--strict` or `[checks.errors] strict = true` | `--fail-on warning` or `fail-on = "warning"`. Drop `strict = false` for the default `error` threshold. |

- Run `fastapi-canon check errors src --fail-on warning --require-complete`.
  Declare errors for [handlers registered by call](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/07-error-checking.md#transports),
  including `add_api_route`. Move nested registrations to module scope to clear
  `CAN003`, including helpers taking `McpRoutes`, `WebSocketRoutes` or untyped
  `router`, `router.mcp` and `router.ws` parameters.
- Both [checks](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/23-checks-and-diagnostics.md#cli-and-json) use `schema_version`
  and `applications[].report` even for one app. Handle exit 1 for policy failures
  (including incomplete coverage with `--require-complete`) and 2 for invalid input.
  `check composition --app` reads local `fail-on` and `require-complete`.
- For `inspect_app()` and `inspect --format json`, use schema version 3. Drop
  `--websockets` and include `mcp_operations` in [public operation checks](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.56.0/docs/23-checks-and-diagnostics.md#require-access-gates).

| Previous inspection field or type | Replacement |
| --- | --- |
| `websocket_mounts`, `kind="namespace"`, `methods_added_after_mount` | `websockets`, `kind="connection"`, `methods_added_late` |
| `mounts`, `MountInfo(kind, path, authenticated)`, `Installer(mounts=...)` | `mcp_endpoints`, `McpEndpointInfo(path, authenticated)`, `Installer(mcp_endpoints=...)` |

#### Diagnostic names

Match `CheckResult.name` and JSON names by area. Keep colon-separated details.
Use `canon.providers.E004` for WebRTC and `canon.providers.E002` for WebSocket methods, message
streams and gates. After a graph failure, expect dependent checks to be `skipped`.

| Previous name | Replacement in the same order |
| --- | --- |
| `http.routers`, `http.paths`, `http.operation_ids` | `routing.routers`, `routing.paths`, `routing.operation_ids` |
| `http.description`, `http.contracts`, `installation` | `description.http`, `contracts.http`, `composition.installation` |
| `integration.*`, feature checks | `integrations.*`, `checks.feature:<feature>:<callable>` (`checks.feature` when skipped) |
| `http.endpoint_dependencies`, `websocket.method_dependencies`, `webrtc.session_dependencies` | `providers.http`, `providers.websocket`, `providers.webrtc` |
| `mcp.dependencies`, `feature.lifespan_dependencies`, `middleware.dependencies` | `providers.mcp`, `providers.lifespan`, `providers.middleware` |

#### SDK targets and files

1. Use [`app-sdk`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/06-codegen.md#configure) by default. Replace `generator = "websockets"`
   or `"sse"` with `transports = ["websocket"]` or `["sse"]`. Omit `transports` for
   all supported transports. WebRTC requires TypeScript. Set `client-name` for the
   Python class or TypeScript interface (`"Client"` keeps the SSE class name).
2. Supply valid OpenAPI for HTTP and SSE, including `info.title`, `info.version`,
   paths, schemas and resolved local references. Deduplicate filters. Remove
   imports and `model-names` for excluded models. Read `package_name`, `include_bundles`,
   `include_tags`, `operation_names` and `model_names` on `TargetConfig`.
3. Set Python `output` to the parent of each distinct `package`. Choose
   `python-http-client = "httpx"` or `TargetConfig(http_client="httpx", ...)` to
   keep HTTPX. Both default to `httpx2`. Use `package-name` for npm and move
   handwritten `tsconfig.json` aside. Replace symlinks and junctions in current
   and stale output. Keep paths distinct even on case-insensitive filesystems.
4. Replace transport-specific `generate_python_client`, `generate_typescript_client`
   and `write_files` with `fastapi-canon generate`. Replace `--native` with
   `--target web --target python` or `generate(targets=("web", "python"))`.
   Omitting targets runs all, including external commands. Preview with
   `generate --check --diff`. Run `generate` to write files and diagnostic reports.
5. Keep existing SSE and WebSocket manifests for the first run. Commit
   `.canon-app-sdk.json` per package. Read `generation.generator_version` and
   `generation.schema_sha256` there. `write_generated_files` protects unowned
   files by default. Keep `.pending` when retrying an interrupted generation.
6. Import Python clients and errors explicitly through the same package path
   including any app prefix. Star imports follow `__all__`. Use `src/index.ts`
   for TypeScript. Import socket bindings from `<package>.websocket.bindings`
   or `<package-name>/bindings/<module>`.
7. For WebSockets, call `TasksClient(url)` or `createClient({ baseUrl })`.
   Import `WebSocketOptions` and connection types from the SDK root. Remove
   fetch options from WebSocket-only and WebRTC-only TypeScript clients.
   Include `http` for HTTP helpers. Rename conflicting models with `model-names`.
8. In generator extensions, replace `problem_runtime("python")` with
   `python_problem_runtime()`. Use the SDK's `src/runtime/problem.ts` for TypeScript.
   Regenerate to use field translation with pre-ES2022 compiler libraries.

#### SDK namespaces and fields

- Use `Router(namespace="projects")` or dotted operation IDs for `api.projects.get()`.
  Call unqualified operations as `api.health()`. Remove undeclared tag, `http`,
  `streams` and `websocket` prefixes. Regenerate `namespaces/` in place of `features/`.
  Resolve duplicates via namespaces or `operation-names`. For WebSocket route
  key collisions such as `task.list_items` and `task_list.items`, change `name=` or the namespace.
- Use `api.projects.delete()` in place of `_delete()` or `delete_()` and
  `api.index`, `api.record` or `api.promise` for those WebSocket namespaces.
  Use `parseUrl` in TypeScript, `parse_url` in Python and `HttpValidationError`
  for `HTTPValidationError`. Use `value_1st` for digit-leading Python names.
  Rename URL variables colliding with `url`, `lazy` or `reconnect`.
- Use camelCase in TypeScript across transports, including `connect()`, `endpoints.*()`,
  path, query and header inputs, bodies, models, error extensions, events, typed
  messages and nested union values. Call `api.projects.get({ projectId: 42, includeMembers: true })`.
  Resolve alias collisions in the contract.
- Access `project_id`, `owner_id`, `run_id` and `X-Request-ID` as `projectId`, `ownerId`,
  `runId` and `xRequestId`. Use `größe` and `maßEinheit` for `größe` and `maß_einheit`.
  Preserve wire names, dictionary keys, validation paths and raw JSON.
- Regenerate TypeScript clients for tagged unions. Pass the declared tag value
  and the matching variant's camelCase fields, even when other literals overlap.
- Use exported Python `StrEnum` members for string enums in HTTP models even without SSE.
  Pass `ProjectStatus.READY` and read `status.value` for the wire string.
  Handle invalid SSE arguments at the method call.
- Regenerate Python SDKs to [send several files](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/08-file-transfers.md#uploads) and
  omit `None` in multipart forms. Fix the `body` fields type checkers now report and
  annotate stored bodies with the generated form, e.g. `FilesUploadForm`.
- Declare each success status and its media types in OpenAPI. Regenerated TypeScript
  clients raise `ProtocolError` on undeclared combinations.

#### Credentials and lifecycle

- Regenerate both SDKs. Refresh callbacks may use HTTP methods on their own client.
  Handle a nested 401 directly. In TypeScript this applies to all HTTP calls started
  during refresh. TypeScript accepts async callbacks returning a boolean. Return
  `false` to stop a refused WebSocket handshake without retrying.
- Replace `ClientAuth(get_headers=...)` and `websocket_headers=` with
  `ClientAuth(get_credentials=...)`. Return headers per `AuthContext.transport`.
  Use `on_credentials_expired` to renew or return `False` to decline for one request.
  Socket and binary handshakes can retry once. Handle `RuntimeError` on Python
  client shutdown during renewal and `CancelledError` on explicit task cancellation.
  Drop HTTP-only arguments for WebSocket-only clients.
- Replace Python `close()` with `aclose()` on clients, sessions, sockets, binary
  streams and custom transports. Await it again after cancellation to join cleanup.
  Native sockets keep `close()`. In TypeScript, use `await api.close()` or add
  `ESNext.Disposable` for `await using` with `AsyncDisposable` clients.
- Set `websocket=WebSocketOptions(...)` on the Python client for shared connections.
  Open sessions with `api.terminal.connect()` and opt in with `reconnect=True`.
  After a shared connection fails, another call can reopen it.
- Replace `with_transports(fake)` with `websocket=WebSocketAdapter(transports=fake)`
  or `withTransports(fake)` with `websocket: { transports: fake }`. Supply credentials
  via `auth`. Sessions share one reader. Use a socket factory for `reconnect` and
  `on_state_change` or `onStateChange`. Injected transports are borrowed and receive
  best-effort stream cancellation. Set `close_transport=True` or `closeTransport: true`
  to transfer ownership.

#### WebSocket connections and streams

- Export contracts again and regenerate clients. Pass URL variables in their declared
  type. A router whose WebSocket path has variables, such as
  `WebSocket("/{project_id}/session")`, opens one connection per value.

  | Replace | With |
  | --- | --- |
  | `WebSocketOptions(project_id="42")` and `api.projects.rename(...)` | `async with api.projects.connect(project_id=42) as project:` and `project.rename(...)` |
  | `websocket: { projectId: "42" }` and `api.projects.rename(...)` | `await using project = await api.projects.connect({ projectId: 42 })` and `project.rename(...)` |
  | `task_id="4"` on Python sockets, binary streams and `chat_url()` | `task_id=4`. Pass `float`, `UUID`, `datetime` and exported enums the same way. |
  | `taskId: "4"` on TypeScript sockets, binary streams and `chatUrl()` | `taskId: 4` |
  | `api.tasks.chat(tone="asking")` for Python query inputs with an enum | `tone=Tone.ASKING` |

  Set `namespace=` on such routers and those they include. Pass `reconnect` to `connect()`.
  Rename variables called `reconnect` or `on_state_change`. Pass sockets and binary
  streams their own path variables on each call. Pass raw values, since clients
  percent-encode them. Stop passing `.` and `..`. Variables of older contracts stay strings.
- In SDKs replace `ServerName`, `servers`, `server`, `open_servers`, `WebSocketServerInfo`,
  `WebSocketServerVariable` and `ServerVariables` with `ConnectionName`, `connections`,
  `connection`, `open_connections`, `WebSocketConnectionInfo`, `WebSocketConnectionVariable`
  and `ConnectionVariables`. Use camelCase in TypeScript, e.g. `openServers` becomes
  `openConnections`. Keep `servers` in OpenRPC.
- Replace listeners with `@router.ws.stream()`. Re-export `x-canon-streams` in place
  of `x-canon-notifications` and `x-canon-notification-types`. Use `WebSocketStreamInfo`,
  `defineStream` and `messageStreams`. Implement `stream_messages()` and optionally
  `start_stream_messages()` on custom transports (`streamMessages` and `startStreamMessages`).
- Rename `notification_queue_size`, `notification_overflow`, `on_overflow` and
  `dropped_notifications` to `stream_queue_size`, `stream_overflow`, `on_stream_overflow`
  and `dropped_stream_messages` (camelCase in TypeScript). Use `WebSocketStreamOverflowHandler`.
  Replace `close` with the default `error` or choose `drop_oldest`. Rename the TypeScript
  binary `streamQueueSize` option to `binaryStreamQueueSize`.
- Catch `WebSocketConnectionLostError` when starting a stream on a closed client.
  On abnormal TypeScript socket closure, handle `WebSocketRefusedError` or
  `WebSocketFailedError` after buffered messages. Await upload `end()` before closing.
  Only `1000` confirms completion. Handle `WebSocketClosedError` on local abort and
  `WebSocketFailedError` on peer close `1001`.

#### Durations and timeouts

- Use Python `timeout_seconds` for HTTP, `RequestOptions` and binary `end()`.
  SDK-owned SSE connections allow idle reads and use a 10-second connect timeout.
  Override with `timeout_seconds` on the client or request.
- Append `_seconds` to `request_timeout`, `retry_attempt_timeout`, `reconnect_initial_delay`,
  `reconnect_max_delay` and `retry_delay`. Read `duration_seconds` or `durationMs` on
  middleware calls and outcomes. Rename `retryDelay` to `retryDelayMs`.
- Supply finite nonnegative limits in timer range. Replace `Infinity` on uploads
  with `end(timeout_seconds=None)` or `end({ timeoutMs: null })`.

#### Client errors

Import [SDK errors](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/06-codegen.md#errors-in-clients) from the package root.

| Replace | With |
| --- | --- |
| `ClientError`, `WebSocketClientError`, `ViewerError`, `StreamParseError` | `ApiError`, `WebSocketError`, `WebRtcError`, `EventStreamParseError` |
| Python `WebSocketNotificationValidationError` | `WebSocketStreamValidationError` |
| `WebSocketStreamClosed`, `WebSocketStreamFailed`, `WebSocketStreamRefused`, `WebSocketStreamsUnavailableError` | `WebSocketClosedError`, `WebSocketFailedError`, `WebSocketRefusedError`, `WebSocketOpenerError` |
| Upload `TimeoutError` or `WebSocketStreamTimeout` | `BinaryStreamTimeoutError` |

- Branch on string `error.code`. Use `close_code` or `closeCode` (including WebRTC
  results), `numeric_code` or `numericCode` for JSON-RPC, and `timeout_seconds` or `timeoutMs`.
- Catch the same Python problem class for HTTP and SSE, including `canon.problem`
  events. Read `error.status` for HTTP responses. Embedded problems have no response
  status. Handle malformed `application/problem+json` or conflicting codes and
  statuses as `ProtocolError`, other non-problem HTTP failures as `HttpError`.

#### Example applications

- Set `DATABASE_URL` before importing `app.main` in the [reference service](scripts/reference-service/README.md).
  Pass `composition.for_test(features=["tasks"], database=db, telemetry=options)`
  to `create_app` in place of separate arguments.
- Generate Projects targets `python` and `web`. Import `ProjectsClient` and `ProblemError`
  together. Use TypeScript `createClient` and `problemFrom` in place of separate socket
  connections and `problemOf`. Regenerate typed callbacks and expect `float` from `CalcSession.call()`.

### Added

- Inject `ServiceScope[T]` for a registered service class without declaring
  another provider. Use `async with services() as service:` to share one
  request scope across calls. Explicit scope providers still take precedence.
- Install `fastapi-canon[settings]` and inherit from
  [`fastapi_canon.integrations.Settings`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/16-logging.md#protect-application-events)
  to register `SecretStr` and `SecretBytes` values automatically. Validation
  messages hide inputs by default.
- [Register settings secrets](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/16-logging.md#protect-application-events)
  with `register_secrets(settings)` or pass an existing source to
  `Redaction(secret_source=loaded_secrets)`. Running loggers pick up new values.
- `McpRoutes` in `fastapi_canon.integrations.mcp` annotates `router.mcp`.

### Fixed

- Regenerate SDKs for unknown enum values and recursive unions. Fields keep their
  SDK names when the server adds enum members. Recursive variant selection
  avoids repeated traversal of the same object and schema.
- Regenerate WebSocket clients to drain queued messages, route concurrent
  streams to their subscribers and close clients with pending requests.
- `fastapi-canon explain` uses current API names and working guide links, for
  example `fastapi-canon explain canon.providers.E004` for WebRTC sessions.
- Regenerate SDKs that declare `http_statuses=`. Any number of statuses generates, and
  undeclared ones raise `ProblemError` instead of `ProtocolError`.
- Sockets, binary streams and router-owned connections without `version=` use the
  [contract version](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.47.0/docs/websockets/01-methods-and-namespaces.md#contract-version)
  of `Composition(websocket=WebSocket(version=2))`. Regenerate clients whose version changes.
- Parallel calls on one WebSocket connection share their SESSION services.

## 0.46.0 - 2026-12-25

### Breaking changes

Start with the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.46.0/docs/24-upgrading.md#upgrade-to-0460).

- Declare MCP tools, resources and prompts on a router. `McpServer` is removed:

  | Before | After |
  | --- | --- |
  | `McpServer("Portfolio")` in `McpMount(namespace="portfolio")` | `Router(namespace="portfolio")` in `Feature(routers=[...])` |
  | `@server.tool`, `@server.resource(uri)`, `@server.prompt` | `@router.mcp.tool`, `@router.mcp.resource(uri)`, `@router.mcp.prompt` |
  | `server.add_tool(f)`, `server.tool(f, name="x")` | `router.mcp.tool(f)`, `router.mcp.tool("x")(f)` |
  | `@server.tool(timeout=5)` | `@router.mcp.tool(timeout_seconds=5)` |
  | `McpServer(raises=[...])` | `Router(raises=[...])` |
  | `McpServer(mask_error_details=True)` | `Mcp(mask_error_details=True)` |
  | `McpServer(session_state_store=store)` | `Mcp(session_state_store=store)` |
  | `McpServer(providers=[...])` for skills, `lifespan=`, `server.mount(...)` | `FastMCP(...)` in `McpMount` |

- Move tools that use `Inject[T]` or `raises=` off mounted servers. `McpMount`
  serves a `FastMCP` server with FastMCP's own dependencies.
- Catch `DeclaredToolError` in MCP middleware instead of around `server.call_tool()`.
- Rerun `fastapi-canon check errors src --strict --require-complete`. It follows
  `@router.mcp.*` and skips every `FastMCP` server.
- Declare WebSocket methods and streams with `@router.ws.method()` and
  `@router.ws.stream()`. `WebSocketNamespace`, `WebSocket(namespaces=...)`,
  `Feature(sockets=...)` and `router.include_websocket()` are removed. Apply the
  [replacement table](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.46.0/docs/24-upgrading.md#move-websocket-operations-onto-routers).
- Routers share one connection at `/ws`. Move its settings to
  `Composition(websocket=WebSocket(...))`, or pass `websocket=WebSocket(path)` to
  a router to keep its own path.
- Review `requires=` and `raises=` on routers that now declare WebSocket
  operations. Gates run for each call, or at the handshake of the router's own
  connection, and operations inherit the errors.
- Replace `dependencies=` with `requires=` on a router that joins a connection
  declared above it. Canon now rejects such dependencies.
- Rerun `fastapi-canon check errors src --strict --require-complete`. It follows
  `@router.ws.method` and `@router.ws.stream` and reports `CAN003` for a
  `websocket=` that is not a `WebSocket(...)` call or a module-level name.
- Regenerate clients. A session opens only the connection of its own namespace,
  and a feature or bundle selection exports only its own operations on the shared
  connection.
- Allow time in `connection_timeout_seconds` for the ICE provider, peer opening
  and negotiation together. Increase the timeout if their combined duration
  exceeds it. Recovery after connecting still gets the full timeout.
- When yielding `signaling_peer()`, match `offerer`, `audio` and `video` on both
  endpoints. An incompatible upstream now rejects the handshake with HTTP 502.
- Make peer methods cancellation-safe and release resources in `finally`.
  A disconnect can now cancel an in-flight call and discard queued signals.
- Regenerate the TypeScript app SDK and add `waitForFirstFrame()` and
  `videoStats()` to any custom implementations of `ViewerSession`. See the
  [viewer guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.46.0/docs/11-webrtc.md#watch-from-typescript).

### Added

- Declare MCP tools, resources and prompts on a router with
  [`@router.mcp.tool`, `resource` and `prompt`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.46.0/docs/12-mcp.md#a-tool). They use
  the router's namespace, [gates](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.46.0/docs/12-mcp.md#authentication) and errors.
- `Mcp(session_state_store=...)` shares `UserSession` state between replicas.
- `check composition` no longer reports mounted `FastMCP` servers as `skipped`.

### Changed

- `canon.mcp.W001` is reported only when a feature mounts an MCP server.

## 0.45.0 - 2026-12-24

### Breaking changes

Start with the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/24-upgrading.md#upgrade-to-0450).

- In tests, omit `headers=`, `query_params=` and `params` of `InMemorySocket` and
  `WebSocketTestClient` instead of passing `None`. They now default to an empty mapping.
- Add the `Composition` prefix to WebSocket entries in `exclude_success`, log filters
  and dashboards. WebSocket log records, `canon.websocket.route`, `WS` span names and
  `scope.endpoint.path` now carry the full route template, as HTTP records do.
- Register an APP provider for an `asyncio.Event` subclass passed as `wakeup=`. Replace
  `wakeup=asyncio.Event` and other classes with such a subclass. Canon rejects them
  when you declare the handler.
- Rerun `fastapi-canon check errors src --strict --require-complete`. It now
  [checks](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/07-error-checking.md#transports) message streams, binary streams,
  sockets, WebRTC sessions and MCP tools. Declare the reported errors in `raises=`.
  MCP resources and prompts report `CAN003`.
- In tools that read the JSON report, skip `CAN004` diagnostics. They are notes,
  not contract gaps.
- For a new `CAN003` on `.method`, `.stream`, `.socket`, `.tool`, `.resource` or
  `.prompt`, declare the Canon router, namespace or server at module level. If the
  object is not Canon's, annotate it with its type.
- With `--fail-on warning`, resolve the new warnings `canon.errors.W001`,
  `canon.mcp.W001` and `canon.database.W001`. Run `fastapi-canon explain CODE` for the fix.
- Review apps that run `check composition --app` or call `check_app(app)`. The report now
  includes skipped checks and warnings from `build()` and checks HTTP and WebSocket routes
  added later. Bind the services it reports. With `--require-complete`, these are skipped
  and exit with 2:
  - Sockets and binary streams. Use WebSocket methods or message streams where they fit.
  - Plain `FastMCP` servers. Use `McpServer`.
  - Containers you install yourself. Register the providers on a `Feature`.
  - Route classes with their own injection. Subclass `DishkaRoute` instead.

  Otherwise drop `--require-complete`.

- Bind every service injected with `Inject[T]` on a plain `APIRouter` or a custom route
  class. A missing binding now fails `build()` with `canon.providers.E003`.
- Register every service that MCP tools, resources and prompts inject. A missing binding
  now fails `build()` with `canon.providers.E008` instead of the first call.
- Allow `gates` on operations, `websocket_operations` on features and `mounts` in
  `inspect_app()` and `fastapi-canon inspect --format json` results.
- If you build an `IntegrationContext` yourself, pass `available=` and `log=`, or copy the
  one you receive with `dataclasses.replace()`. Both are required. Forward `mounts` when
  you wrap an `Installer`, and `check_route()` when you wrap an `Integration`.
- Require nothing but the `Service` in a `Telemetry(sdk=...)` factory. Bind other
  required parameters with `functools.partial(otlp, endpoint=url)`. They now fail when
  you declare `Telemetry`.
- Autogenerated revisions that drop a column now fail. Pass
  `--allow-drop-column TABLE.COLUMN` or `allow_drop_columns=[...]` for each one.
- Replace `fastapi_canon.integrations.database.cli.main([...])` with
  `run_migrations("app.main:create_app", "upgrade", "head")`.
- `fastapi-canon db` keeps your working directory. Run it where the app runs, or
  make paths such as `env_file=".env"` and `sqlite:///app.db` absolute. Replace
  `AlembicMigrations(directory="migrations")` with
  `directory=Path(__file__).parent / "migrations"`. A relative path no longer
  resolves beside the configuration file.
- `fastapi-canon db` reads `fastapi-canon.toml` before `pyproject.toml`. If both
  exist, move `[tool.fastapi-canon.database]` to `[database]` in `fastapi-canon.toml`
  or pass `--config pyproject.toml`. Keep only `target` in that table; `db` rejects
  other keys.
- Re-export OpenRPC and WebRTC contracts and regenerate Python and TypeScript clients.
  Binary streams, sockets and WebRTC sessions now list the query inputs of their gates
  and dependencies. Pass required ones to the generated method, or set
  `include_in_schema=False` on `Query()` to leave them out.
- Give query inputs with the same name on one stream, socket or WebRTC session the same
  type and default. Export rejects conflicting declarations.
- Give required query inputs on a JSON-RPC `WebSocket` a default, or set
  `include_in_schema=False` and add them when connecting. Export now rejects them because
  generated clients cannot send them.
- List the authentication gate first in `requires=`. An invalid gate input now answers 422
  before later gates run, and the problem lists only that gate's errors.
- In tests, expect the query string in `handshake.path` of sockets opened through
  `InMemorySocketFactory`.
- Remove `messages=` from `@router.socket`. Inject `TextSocket` in place of
  `messages=(MessageType.TEXT,)` and `BinarySocket` in place of
  `messages=(MessageType.BINARY,)`. `MessageType` and `Socket.messages` are gone.
- Re-export contracts and regenerate clients. A stream that yields a `type` alias of
  a union or of a container such as `list[Model]` now refers to a schema of that
  name, and generated clients export it.
- In Python clients, compare the tag of such a union discriminated by `type` with
  its generated enum. Replace `event.type == "lamp.changed"` with
  `event.type == HomeEventType.LAMP_CHANGED`.
- Generated clients type text-only and binary-only sockets by their message type. In
  Python, annotate them as `Socket[str, str]` or
  `Socket[bytes, bytes | bytearray | memoryview]` instead of `Socket`.
- Regenerate your clients. With `reconnect`, a lazy WebSocket connection now also
  retries a transient first failure. This includes shared calls of the TypeScript app
  SDK. A call then fails after its request timeout instead of at once. To keep failing
  at once, set `reconnectMaxAttempts: 1` or `reconnect_max_attempts=1`, which also
  limits later reconnects to one attempt.
- In TypeScript, check `confirmed` before you sign a user out in `onCredentialsExpired`.
  The callback now also runs with `confirmed: false` when a WebSocket handshake fails
  without a visible status, for example because the server is down.
- If credentials expire again right after a renewal, TypeScript clients now stop instead
  of reconnecting. Let `onCredentialsExpired` return only after the new credentials work.
- Aborting a TypeScript message stream while it opens now rejects with the abort reason.
  Check `signal.aborted` instead of catching `WebSocketTransportError`.
- Catch `ProtocolError` instead of Pydantic's `ValidationError` for invalid HTTP
  response bodies in Python app SDKs. The original error is its `__cause__`.
- In TypeScript app SDKs, annotate `problemFrom(error)` as `Problem | null` before you
  compare a code that your contract does not declare.
- Regenerate your clients and review code that catches `TransportError`. It now means
  that no usable answer arrived. Catch `HttpError` for HTTP error responses,
  `ProtocolError` for answers outside the contract, including `StreamParseError`, or
  `ClientError` for all of them. In TypeScript, `WebSocketClientError` and most of its
  subclasses are no longer a `TransportError`. Only `WebSocketTransportError` and its
  subclasses are.
- Catch `HttpError` instead of `TransportError` when the body of an HTTP error response
  cannot be read in a Python app SDK. The status is known.
- Rename models called `ClientError`. In `app-sdk` targets, use `model-names`, also for
  `ProblemByCode`, `WebSocketConnectError` and `WebSocketRemoteError`. For `sse` and
  `websockets` targets, rename the model in your app.
- In `app-sdk` targets, use `operation-names` to rename operations that collide with a
  socket's new `<name>_url` or `<name>Url` method.
- Regenerate Python app SDKs. `.canon-app-sdk.json` moved from the output directory
  into the package.
- Re-export contracts and regenerate clients. `openapi.json` is OpenAPI 3.1.0 unless
  the document uses a 3.2 field, such as the `itemSchema` of SSE and JSON Lines
  streams. It also drops FastAPI's unused `HTTPValidationError` and `ValidationError`
  schemas.
- `IceServer` omits an unset `username` and `credential` instead of sending `null`.
  If your own messages contain it, read both as optional and regenerate their clients.
- A `@webrtc` generator must yield its peer within `connection_timeout_seconds`, or the
  handshake fails with 503. Raise the setting if opening a peer takes longer.

### Added

- `seconds=`, `poll_seconds=` and `concurrency=` of `Background` accept a function
  with injected APP services. Return `None` to
  [leave the handler off](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/13-background.md#read-options-from-settings).
- `check composition --app` warns with `canon.logging.W001` when an `exclude_success`
  entry matches no route of the built app.
- `check errors` notes an operation's own `raises=` entries that no analyzed path
  raises as `CAN004`.
- Record a reviewed `check errors` finding under
  [`[[checks.errors.reviewed]]`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/07-error-checking.md#reviewed-findings).
  An entry that matches no finding of a complete operation fails the run.
- `inspect_app(app)` and `fastapi-canon inspect` list the
  [gates of each operation](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/23-checks-and-diagnostics.md#test-which-operations-are-public),
  WebSocket operations and MCP mounts with their authentication state.
- Composition checks warn when an `Error` maps a broad built-in exception, when root
  gates do not cover the MCP mount and when a message stream keeps a database session open.
- Pass optional secrets to `Redaction(secrets=[...])` directly. `None` is skipped.
- Let a [custom SDK factory](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/10-observability.md#tracing) take the composition's
  `Service` and pass `service_resource(service)` to its providers, so spans and logs
  share one identity.
- Read `uninstrumented_ports` of each feature in `inspect_app(app)` or
  `fastapi-canon inspect` to find your provided classes with `async` methods that have
  no instrumentation. It is `None` without `telemetry=`.
- Replace what a gate returns with `composition.override(signed_in.returning(user))`.
- Read a message stream in tests with
  [`WebSocketTestClient.stream()`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/integrations/websockets/13-transports.md#test-the-application).
- Wrap a test in `async with running(app) as services:` from `fastapi_canon.testing`
  to [run the app and resolve its services](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/14-testing.md).
  `services.request(identity)` opens a REQUEST scope with the values of your gates.
- `fastapi-canon db revision --rev-id` and `AlembicMigrations.revision(rev_id=...)`
  set the revision id.
- `AlembicMigrations(metadata=...)` works together with feature tables as the full
  migration schema, so columns the models no longer declare
  [stay in place](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/09-database.md#keep-retired-columns). It may only add to them.
- `installed_database(app)`, its `InstalledDatabase` type and `run_migrations()` in
  `fastapi_canon.integrations.database`
  [test and run migrations](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/09-database.md#migrations) from Python.
- Declare `Header()`, `Cookie()` and `Query()` parameters directly on gates.
- Pass `raises=` to `@authenticated` to document and map failures besides the 401.
- Pass query inputs to binary streams and sockets in generated clients.
- `TextSocket` and `BinarySocket` type the messages of an
  [untyped socket](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/integrations/websockets/05-sockets.md#accept-one-message-type)
  as `str` or `bytes`.
- Pass `onReopen` or `on_reopen` when you open a message stream to refresh your state
  after a reconnect. Regenerate your clients.

Regenerate your clients to use these additions.

- `timeout=` on Python app SDK clients as the default for HTTP calls.
- `WebSocketRemoteError` and `WebSocketConnectError` in the app SDK root, and typed
  socket URLs such as `api.browser.rfb_url(browser_id=...)`.
- TypeScript `problemFrom` narrows by `code` and accepts one:
  `problemFrom(error, "home_rejected")`.
- TypeScript HTTP calls accept `keepalive` and `cache`. Return `false` from
  `onCredentialsExpired` to keep the original 401.
- `ClientError` as the base of all error classes in generated clients, including
  `ViewerError` and `WebSocketStreamTimeout`.
- `fastapi-canon generate` accepts `--config` several times for
  [several services](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/06-codegen.md#several-services-in-one-repository). Python
  app SDKs of different configurations can share an output directory.
- `signaling_peer` drives a `@webrtc` endpoint from Python, for
  [relays and tests](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.45.0/docs/11-webrtc.md#relay-and-test-from-python).

### Changed

- Canon's own checks run on Smelt 0.34.0. Applications need no changes.
- The startup check and `db check` name the database revision and the expected head, and
  say when the code does not know the database revision.

### Fixed

- A message stream's `finally` block runs before its injected services close when the
  stream is cancelled, a send fails or a payload is invalid.
- An SSE handler's `finally` block runs before its `Depends` resources close when the
  client disconnects.
- `wakeup=` with an `asyncio.Event` subclass wakes the handler. Canon resolves the
  instance that request handlers inject.
- Return the validation problem for an invalid gate input instead of a 500 when a later
  gate injects that gate's value.
- TypeScript clients renew credentials once and retry once when a WebSocket handshake is
  refused, also in browsers, which hide the status. Regenerate your clients.
- Shared calls of the TypeScript app SDK reject with the error that ended the connection,
  such as `WebSocketConnectError`, instead of "The client was closed".
- TypeScript HTTP calls throw `TransportError` instead of a plain `TypeError` when a
  response body breaks off. Regenerate your clients.
- Exported OpenAPI documents no longer define `HTTPValidationError` and
  `ValidationError` once Canon has replaced every response that referenced them.

## 0.44.0 - 2026-12-23

### Breaking changes

See the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.44.0/docs/24-upgrading.md#upgrade-to-0440).

- Pass integration settings directly. Replace
  `Feature(integrations=FeatureIntegrations(tables=[OrderRow]))` with
  `Feature(tables=[OrderRow])` and
  `Composition(integrations=AppIntegrations(database=db))` with
  `Composition(database=db)`. The other settings keep their names. Rename
  `custom=[...]` to `integrations=[...]`.
- Review `for_test()` calls. Integrations you omit are now inherited, including
  the database. Pass `None` to disable one.
- If you inspect `Feature`, `Composition` or `Composition.for_test`, read the
  individual keyword-only settings instead of looking for a catch-all parameter.
  Catch `TypeError` for unknown keywords without matching the full message.
- Read `feature.all_integrations` and `composition.all_integrations` in place of
  `feature.integrations.parts` and `composition.integrations.enabled`.
- Expect invalid or repeated `tables=` entries to fail in `build()` or `check()`
  instead of when you create the feature.
- Review log queries and alerts that read masked fields. Fields ending in terms such
  as `_password`, `_token`, `_secret` or `private_key` now contain `[REDACTED]`.
  Rename fields that hold no secret, for example `design_token` to `design_name`.
- Read Pydantic models and dataclasses in log fields as JSON objects instead of
  their `repr` string. Pass `repr(value)` to keep a string.
- Re-export contracts and regenerate Python and TypeScript clients, then
  [replace the RPC names](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.44.0/docs/integrations/websockets/11-migration.md#replace-rpc-names). Generated
  `Rpc*` types are now `WebSocket*`, `rpc` options and packages are `websocket`
  and OpenRPC extensions use `x-canon-*` instead of `x-rpc-*`. Generation rejects
  contracts with `x-rpc-*`, including request metadata.
- Regenerate WebSocket clients. Rename TypeScript schemas or client classes
  that collide with generated exports such as `WebSocketOptions`. In an app SDK,
  set `model-names` to rename a schema without changing the contract.
- Update tools that use `inspect --rpc`, the `rpc.request` log event or the
  `canon.websocket.rpc.*` metrics to the
  [new names](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.44.0/docs/integrations/websockets/11-migration.md#replace-rpc-names).
- Read message streams from `namespace.streams` instead of `.subscriptions`.
  Move binary handlers and content types to `@router.stream(path)`. Namespace
  decorators now reject them at declaration time.
- Update `inspect --websockets --format json` consumers to schema version 2.
  Read `kind` to distinguish `namespace`, `socket` and `binary_stream` mounts.
  Read message stream names from `streams`.

### Added

- Pass your application's secrets to `Redaction(secrets=[...])` to
  [mask them everywhere in the logs](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.44.0/docs/10-observability.md#protect-application-events),
  including escaped forms.

### Changed

- Mask passwords in URLs, authorization, cookie and key headers, assignments, JSON,
  URL fragments and signatures, JWTs, `sk-` keys and private keys in logged text.
- Log `<unreadable ClassName>` for a value that fails to render instead of losing
  the record.
- List a class in `instrumentation=[TaskRepository]` to instrument it with
  default options. `Instrumentation` accepts the class as its first argument.

## 0.43.0 - 2026-12-22

### Breaking changes

See the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/24-upgrading.md#upgrade-to-0430).

- Regenerate the TypeScript app SDK for receive-only WebRTC viewers. Replace
  custom signaling clients with the generated feature method. In exhaustive
  auth handlers, handle the new `webrtc` transport with cookies or query tickets.
  Supply declared query inputs alongside path arguments. Set `timeoutMs` to
  override the exported setup timeout. When replacing legacy signaling,
  migrate both peers, read `closed` as `{ code, reason }` and use `getStats()`
  for application-specific first-frame and stall detection.
- Regenerate contracts for applications with `@webrtc` routes. Include
  `contracts/webrtc.json` in offline builds and move any hand-written file
  at that path before running `fastapi-canon generate`. Refresh offline copies
  for query inputs and setup timeouts. Give path and query inputs distinct names.
- Import `WebSocketNamespace` and `WebSocketOptions` from `fastapi_canon`.
  Replace `WebSocketChannel(namespace="tasks")` with `WebSocketNamespace("tasks")`
  and `ChannelOptions` with `WebSocketOptions`. Rename `channels=` and `.channels`
  to `namespaces=` and `.namespaces`, `.child()` to `.namespace()`. Read the
  qualified name via `.name` (empty for anonymous groups).
- Declare RPC handlers on a `WebSocketNamespace` and list it in the now required
  `WebSocket(namespaces=[...])`. This replaces `default_namespace=`,
  `@socket.method()`, `@socket.stream()`, `socket.namespace()`, `.include_channel()` and
  `connection=` on the socket. Method names and clients stay the same. Follow the
  [replacements](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/24-upgrading.md#update-websocket-applications).
- Re-export OpenRPC documents and regenerate Python and TypeScript clients.
  Update consumers of `x-rpckit-*` to `x-canon-*` for `sockets`, `binary-streams`,
  `transport`, `protocol` and `code`. Read `x-canon-problem-schema` in place of
  `x-rpckit-details-schema`. Commit the new `.canon-websockets-sdk.json` in place of
  `.rpcgen/manifest.json`.
  See the [WebSocket migration guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/integrations/websockets/11-migration.md).
- Update metric and attribute filters from `rpckit.*` to `canon.websocket.*`.
  Select `fastapi_canon.websockets` instead of `rpckit` for tracer and meter scopes.
- Regenerate Python and TypeScript clients for sockets and binary streams.
  Remove placeholder RPC routes. Move host parameters to `connect()` and
  set the app base URL once. Supply every path argument without a default
  and pass raw values instead of percent-encoded strings.
- Regenerate TypeScript socket clients. For typed JSON bindings, set
  `accepts_typed_messages = True` and use the generated `BoundSockets` types.
  To receive per-call options, declare the exported type with `options=` on
  `SocketBinding` and accept the optional second argument in the opener.
  Pass per-call cancellation in the options after the path inputs. An abort
  also closes a live built-in socket or stream.
- Declare WebSocket failures as [`Error`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/integrations/websockets/07-errors.md) in
  `raises=`. Replace `RpcError` subclasses and `RpcErrorBinding`, and move
  `rejects=`, `closes=`, `rejections=` and `error_mapper=` to `raises=`. Every status is
  allowed. In clients, read `error.data.problem` in place of `error.data.code` and
  `error.data.details`. The numeric code of declared errors is always `-32000`.
  Built-in classes such as `RpcInternalError` are no longer exported.
- Compare close reasons with the error's `code` instead of its title. Refused WebSocket
  and WebRTC handshakes answer with the declared status and Problem Details.
- Replace `CanonWebSocketRouter` with `WebSocket`, `@router.socket` and `@router.stream`
  in a `Composition`. Move `before_accept=`, `hooks=`, `resolver=`, `serve=`,
  `contract()` and `create_server()` to their
  [replacements](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/24-upgrading.md#update-websocket-applications). Serving RPC
  without FastAPI is no longer supported.
- Replace `context=` on `WebSocket`, `@router.socket`, `@router.stream` and in
  `WebSocketOptions` with a gate that returns the value. Replace `ConnectionExpiry` with
  `@authenticated(expires_at=...)` or `connection.expire_at(timestamp)`. Follow the
  [replacements](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/24-upgrading.md#update-websocket-applications).
- Remove `dependencies=` from `WebSocket`, `@router.socket` and `@router.stream`. Use
  `requires=` for checks and
  [`Router(dependencies=...)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/integrations/websockets/01-services.md#capacity-across-connections)
  for setup and cleanup. Router dependencies run before the gates of a mount, so move
  those gates to `requires=` on the router.
- Namespaces passed in `namespaces=` now inherit the
  [errors](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/integrations/websockets/07-errors.md#share-errors) in the socket's
  `raises=`. Regenerate contracts and clients, and handle the added error codes.
- Remove `drain=` from sockets and mounts. Inject the application's drain with
  [`Inject[Drain]`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/integrations/websockets/03-connections-and-events.md#draining-connections)
  and remove your own `RpcDrain` provider and shutdown code. A `Composition` now closes
  open WebSockets when the app shuts down. WebSocket routes need a `Composition`.
- `fastapi_canon.websockets` exports only what handlers, settings and middleware use.
  Import `WebSocket` and `WebSocketNamespace` from `fastapi_canon`, drop the `Rpc` prefix
  from the remaining names and read `scope.outcome.code` in place of `.error_code`.
  Apply the [rename list](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/24-upgrading.md#update-websocket-applications).
- In tests, replace `RpcTestClient` and `RpcTestStream` with `WebSocketTestClient`. Pass
  the composed app to it and to `InMemorySocketFactory`, and drop their other server
  options. Entering a client whose handshake is refused raises `HandshakeRejected`.
- In WebSocket middleware, read `scope.outcome.status` and `scope.outcome.code` in place
  of `scope.outcome.rejection`.
- Generate every client with `fastapi-canon generate` and export contracts with
  `contracts export`. The `sse` and `websockets` commands are gone, together with
  `rpcgen.toml` and `[tool.fastapi-canon.sse]`. Move their settings to
  [targets](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/24-upgrading.md#move-standalone-clients-to-generate), pass
  `base_url` to `connect()` in place of `host` and regenerate the clients.
- Build every app with `Composition`. `ErrorRegistry` and `install_openapi_contracts`
  are internal. Declare errors with `Feature(errors=...)` or
  [`Router(include=..., raises=...)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/24-upgrading.md#assemble-with-composition).
- Import `Inject` from `fastapi_canon` in MCP tools instead of
  `fastapi_canon.integrations.mcp`.
- Annotate every `@gate` function with `-> bool` or the class it returns. Other
  annotations, or none, fail at startup. Keep one gate per returned class on an
  operation, including `@authenticated`.
- Import `render_openrpc` and `OPENRPC_VERSION` from
  `fastapi_canon.websockets.openrpc` instead of `fastapi_canon.websockets.schema`.
- Replace `schema=` on `CanonResponse.binary()` and `.stream()` with
  `CanonResponse(media_type=..., schema=..., description=...)`.
- Import `Generator`, `TargetConfig` and `Rendering` as before from
  `fastapi_canon.codegen.generators`. Other `fastapi_canon.codegen` modules moved
  into `python` and `typescript` subpackages.
- With `Logging`, requests, WebSocket connections and background jobs start with
  an empty structlog context. Move values bound before startup to
  `Logging(fields=...)`. Allow `job_name` and `job_id` in background records and
  plain UUID strings in place of `UUID('...')`.
  See the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/24-upgrading.md#update-log-context).
- Replace `logs.activate(service=...)` with `activate_logging(logs, service=...)`
  and `logs.uvicorn_config(service=...)` with `uvicorn_config(logs, service=...)`.
  Import both from `fastapi_canon.logging`.

### Added

- Return a class from [`@gate`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/05-composition.md#access-gates) to supply the
  checked value through `Inject[T]` on every transport. RPC gates supply a new value
  for each call.
- Catch `fastapi_canon.errors.CanonError` for any Canon failure, or a
  [narrower type](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.43.0/docs/24-upgrading.md#update-exception-handling) such as
  `MigrationError`.
- Background records carry `job_name` and `job_id` when `Logging` is active,
  including Canon's failure records.
- Set `Logging(exclusive=True)` to detach other handlers while Canon logging is
  active, and `overrides={"aiohttp.access": "OFF"}` to silence a logger.

### Changed

- Canon masks `apikey` fields and query parameters by default.
- `RequestLogging(exclude_success=...)` matches the request path when a response
  has no route template, such as a mounted health probe.
- SSE routes use the `route_class` and `responses=` of their router, as other
  operations do.
- `Database.for_test()` and `Telemetry.disabled()` are typed to return the subclass
  they are called on.
- Canon's own checks run on Smelt 0.33.0. Applications need no changes.

### Fixed

- Canon masks bearer tokens that follow an escaped line break, for example in
  JSON text or a `repr()`.

## 0.42.0 - 2026-12-21

### Breaking changes

See the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.42.0/docs/24-upgrading.md#upgrade-to-0420).

- Replace `from fastapi_canon import APIRouter` with
  `from fastapi_canon import Router`. Rename Canon constructor calls and type
  annotations to `Router`. Keep `fastapi.APIRouter` unchanged.
- Replace integration lists with [named settings](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.42.0/docs/05-composition.md#integrations).
  Import `FeatureIntegrations` and `AppIntegrations` from `fastapi_canon.integrations`.
  Pass `integrations=FeatureIntegrations(tables=[OrderRow])` to `Feature` instead
  of `[Tables(OrderRow)]`. Move MCP mounts to `mcp=[...]`, WebRTC sessions to
  `webrtc=[...]` and custom parts to `custom=[...]`.
- Replace `instrument(A, B, expected=errors)` with
  `instrumentation=[Instrumentation(port=A, expected=errors), Instrumentation(port=B, expected=errors)]`
  inside `FeatureIntegrations`. Import `Instrumentation` from
  `fastapi_canon.integrations.opentelemetry`. Copy `component=` to each entry and
  read `spec.port` from each declaration in place of `spec.ports`.
- In `Composition` and `Composition.for_test`, use
  `integrations=AppIntegrations(database=db, telemetry=Telemetry())`.
  Canon installs configured integrations in the order `database`, `telemetry`,
  `mcp`, `webrtc`, then `custom` in list order. Pass `AppIntegrations()` to
  disable integrations in tests. To iterate over registrations, use
  `feature.integrations.parts` and `composition.integrations.enabled`.

### Changed

- The bundled FastAPI Canon skill now guides agents to the relevant APIs in
  the installed package. Its HTTP examples show when operation IDs, response
  models and status codes can be omitted.

### Fixed

- Importing `CanonResponse` from `fastapi_canon` now works as the first Canon
  import in a process.

## 0.41.0 - 2026-12-21

### Breaking changes

See the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.41.0/docs/24-upgrading.md#upgrade-to-0410).

- Move the service name to `Composition(service="tasks", logging=Logging())`.
  Replace `Telemetry(sdk=console(service_name="tasks"))` with
  `Telemetry(sdk=console())` and set `service=` on the same composition.
  Pass `Service(name=..., version=..., environment=...)` for deployment metadata.
  Custom SDK factories still take no arguments.
- Allow `service` in `inspect_app()` and `fastapi-canon inspect --format json`
  results. It contains the declared name, version and environment or is null
  when the composition has no service. Update wrappers for `ProviderContext`,
  `IntegrationContext` and `Telemetry.provider` to accept `service=`.
- Allow `service_instance_id` in JSON logs. Canon masks common credentials
  and formatted exception text in its own output. Use `include_extra` for
  Python log fields you want to retain and avoid reserved field names.
  See [observability](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.41.0/docs/10-observability.md).

### Added

- [`Composition.run()`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.41.0/docs/05-composition.md#outside-the-app) runs a registered
  async use case in a fresh request scope from a script or CLI command.

- Register an async callable use case `T` once and use `Inject[Scoped[T]]` for a
  [fresh request scope per call](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.41.0/docs/09-database.md#short-scopes-for-workers-and-streams).
  `Composition` supplies the wrapper unless you provide it explicitly.

### Fixed

- `fastapi-canon generate --diff` now names files that differ only in line
  endings and reports the expected LF format. [Keep LF on checkout](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.41.0/docs/06-codegen.md#run)
  to avoid repeated drift in CI.

## 0.40.0 - 2026-12-20

### Breaking changes

- Regenerate the [Python app SDK](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.40.0/docs/06-codegen.md#one-python-package)
  with `uv run fastapi-canon generate`. Update the whole package together.
  Set `package` to the full Python import path, such as `acme.projects_client`,
  before generating. Existing calls through the client stay the same.

- Replace the root `WebSocketChannel` import with `WebSocket`. Move the path,
  `name=`, `subprotocol=`, `summary=` and connection options to
  `socket = WebSocket("/ws", default_namespace="tasks")`. The default prefixes
  direct methods and streams. `socket.namespace("projects")` adds an independent
  namespace on the same path. Use a dotted name for nested namespaces.
  Replace `router.include_channel(...)` and `router.include_channels(...)` with
  `Feature(sockets=[socket], ...)` or `router.include_websocket(socket)` to inherit
  a router's prefix and gates. Move handshake `raises=` to `rejects=`.
  Remove unmatched braces from RPC paths, for example change `/{id}}` to
  `/{id}`. See [WebSocket migration](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.40.0/docs/24-upgrading.md).

- Update wrappers that mirror `Composition`, `Composition.for_test` or
  `ContractSelection` to accept `bundles=`. Keep passing `prefix=` and
  `router_factory=` by keyword. Signature introspection now exposes these
  options through typed `**routing`. Call `for_test` with at least one feature
  or bundle.

- [Database](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.40.0/docs/09-database.md) validates feature tables without Alembic.
  Remove duplicate owners, align naming conventions and include all foreign
  key targets. Set `Database(schema_features=...)` for partial runtimes.
  For autogenerated upgrades, repeat `--allow-drop-table NAME` for each
  reviewed removal or pass `allow_drop_tables=["notes", "sales.drafts"]`
  to `AlembicMigrations.revision()`. Replace blanket approvals with exact names.
- `Database.for_test()` now uses a temporary SQLite file per engine. Allow
  writes to the system temporary directory. Close PostgreSQL transactions
  before teardown to avoid a timeout when dropping the test schema.
- Update wrappers around `Database.for_test()` to accept the keyword-only
  `flatten_schemas=False` parameter. Pass `True` for named schemas in
  [SQLite tests](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.40.0/docs/09-database.md#isolated-tests). Give each table a unique
  name across the selected schemas.

- [Background shutdown](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.40.0/docs/13-background.md#failures-and-shutdown) now gives
  all groups a shared five seconds to finish deliveries and periodic passes.
  For immediate cancellation, pass `background=BackgroundOptions(grace_seconds=0)`
  to `build()` or `grace_seconds=0` to `run_background()` or `group.run()`.

- `check errors` now follows `APIRouter(include=[child])`. Check inherited
  gates and dependencies for newly reported errors before enabling strict CI.
- Replace `Workers` with `Background`, `.worker()` with `.task()`,
  `Feature(workers=...)` with `Feature(background=...)` and `run_workers()` with
  `run_background()`. Handlers start with FastAPI by default. Remove
  `workers=True` and [set `background=False` in API-only processes](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.40.0/docs/24-upgrading.md#upgrade-to-0400).
- Unexpected RPC failures always return `-32603` with `internal_error`.
  Catch `RpcRemoteError` for these failures, including on methods with Canon
  error declarations. Remove checks for `ProblemError` with `internal_server_error`
  from this RPC fallback. Keep handling declared problems as before.
- `Composition.build()` now leaves process-wide logging untouched. Run tests
  inside `with TestClient(app):` to activate logging. Handle configuration
  conflicts at lifespan startup and use the same settings for concurrent apps.

### Added

- Route events from an application source to typed
  [background handlers](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.40.0/docs/13-background.md) with `@background.on(EventType)`.

- Group related features with [`Bundle`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.40.0/docs/05-composition.md#bundles).
  Select bundles for tests, contract export and Python or TypeScript
  `app-sdk` targets using `include-bundles`.

- Inspect owners and foreign keys offline with `fastapi-canon db tables`.
  Use `Database.for_test()` for isolated SQLite or PostgreSQL tests. Pass
  `sqlite_advisory_locks="ignore"` to run SQLite tests without advisory locks.

- Register [`@webrtc` endpoints](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.40.0/docs/11-webrtc.md) on features to signal an
  application-owned peer. Use `WebRTC` to customize ICE servers and timeouts.
  Endpoints inherit the composition's shared prefix and root router gates.
- Custom [integrations](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.40.0/docs/05-composition.md#integrations) can set
  `auto_enable = True` to supply defaults when a feature contributes a part
  and read the shared root router from `IntegrationContext.root_router`.
  Route checks can read `RouteContext.dependencies` and `RouteContext.integration`.

## 0.39.0 - 2026-12-20

### Breaking changes

- `Composition` adds the keyword-only `logging` parameter. Update wrappers that
  mirror its signature and refresh dependency locks to include structlog.
  Existing `request_logging=True` calls continue to use your own handlers.
- Remove the `sse` and `websockets` extras and use Pydantic >=2.11.2,<3.
  Import `WebSocketChannel` from `fastapi_canon`.
  Move `fastapi_canon.integrations.websockets` and `fastapi_canon.integrations.sse`
  imports to `fastapi_canon.websockets` and `fastapi_canon.sse`. Update
  [logger filters and socket binding entry points](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/24-upgrading.md#transports).
- Remove `WebSocketPolicy`, the interim `WebSocketOptions` and their router
  arguments. Share access checks through `requires=` and pass transport settings
  [at each mount](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/20-routers.md#share-websocket-connection-options).
  Drop the `Rpc` prefix from
  [twelve transport types](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/24-upgrading.md#websocket-imports-and-router-options).
- Remove `strict_errors=`. Declare public application errors with `raises=`.
  Undeclared RPC errors now become `internal_error`. For custom `resolver=`,
  `hooks=`, `before_accept=` or `error_mapper=`, use `CanonWebSocketRouter`.
- Configured structured access logging and OpenTelemetry now cover Canon
  WebSockets automatically. Remove redundant telemetry middleware from mounts.
- `Error` requires keyword arguments. Replace the first positional argument or
  `exception=` with `error=`, as in `Error(error=Missing, status=404, code="missing")`.
  Update [wrappers and class patterns](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/24-upgrading.md#error-mappings).
- Regenerate Python SSE clients. Handle declared HTTP problems with
  `isinstance(error.problem, YourProblem)` and catch `ProtocolError` for
  [invalid declared responses](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/integrations/sse/01-clients.md#http-error-contracts).
- Replace `authenticated(User, error=login_required)` with a typed
  [`@authenticated(error=login_required)`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/05-composition.md#access-gates)
  function returning `User`. Move credential extraction into this function and
  remove the Dishka provider for `User`. Reuse the result with `Inject[User]`.
- Replace `APIRouter(policy=RouterPolicy(...))` with `requires=` for access
  checks and pass `dependencies=` and `raises=` directly to the router.
  Update consumers of `inspect_app()` to recognize `router.requires` and
  `operation.requires` in place of `router.policy` for gate declarations.
- Forward `requires=` and `raises=` in wrappers around Canon WebSocket routes
  and channel mounts. Forward `requires=` on RPC methods and message streams,
  and `raises=` on gate decorators. Keep native WebSockets on a separate router.
  [Shared gates](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/20-routers.md#protect-websocket-operations) check connections,
  calls and subscription opens. Move HTTP-only errors with unsupported handshake
  statuses off mixed routers.
- Register missing Dishka bindings for message streams and RPC gates before
  building the app. Preflight now checks these alongside RPC method dependencies.
- Standalone RPC servers use the default Canon problem URI for declared errors
  without an explicit type. Handle the declared code instead of an internal error.

### Added

- Set `expires_at=` on [`@authenticated`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/integrations/websockets/03-connections-and-events.md#authentication-and-credential-expiry)
  to close WebSockets when credentials expire.
- Enable [structured logging](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/10-observability.md#structured-logging)
  with `logging=Logging(service="tasks")`. Application events and HTTP access
  records share a request ID returned in `X-Request-ID`.
- Declare [workers](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/13-workers.md) on features and opt into FastAPI
  lifespan execution or run them in a separate process.
- [Short scopes](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.39.0/docs/09-database.md#authenticated-streams) opened with
  `Inject[ServiceScope[T]]` or `Inject[Scoped[T]]` in HTTP, SSE and WebSocket
  handlers carry the verified actor into each fresh REQUEST scope.

### Fixed

- The source checker follows parent `requires=` gates through `include_router`
  and `include_routers`, including exceptions raised by their prerequisites.
- Router startup and shutdown handlers run once on FastAPI 0.166 and later.
- On FastAPI 0.167 and later, router options accept `Annotated` dependencies
  and `inspect_app()` reports where each dependency was declared.

## 0.38.0 - 2026-12-19

### Breaking changes

- `Composition.build()` now checks injected HTTP dependencies inherited from
  `router_factory`. Register missing services in a feature provider at request
  scope or longer. If you wrap Canon, forward `prefix=` to `Composition`,
  `include=` to `APIRouter` and `requires=` to routers and HTTP decorators.
  Choose either a nonempty prefix or a custom router factory.
- [Regenerate Python and TypeScript app SDKs](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.38.0/docs/24-upgrading.md#upgrade-to-0380).
  Catch the SDK's `TransportError` for HTTP connection failures. Resolve model
  name conflicts with `model-names` and rename Python clients called
  `ClientAuth` or `AuthContext` with `client-name`. TypeScript code that calls
  `ClientAuth.getCredentials` directly must now handle an absent callback.

### Added

- Protect HTTP routes and SSE admission with [access gates](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.38.0/docs/05-composition.md#access-gates).
  Share a Dishka identity with `authenticated()` and combine `@gate` checks
  with `requires=` on routers and operations.
- Set a shared path prefix on `Composition` and mount several
  [routers or WebSocket channels](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.38.0/docs/20-routers.md) in one call.
- Share credential renewal across HTTP, SSE and RPC in
  [application SDKs](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.38.0/docs/06-codegen.md). Browser clients accept same-origin
  relative base URLs.
- Filter HTTP and SSE methods by operation ID in both SDKs and look up generated
  methods in the manifest. Python reuses identical nested schema declarations
  and accepts unconstrained `JsonValue` references.

### Fixed

- Python RPC models now construct enum members for referenced enum defaults,
  even when the enum follows the model in the contract.

## 0.37.0 - 2026-12-16

### Breaking changes

- Import `WebSocketChannel` in place of `RpcChannel`. Keep `@channel.method()`
  for single results and `router.include_channel(...)` for mounting.
- Replace `@channel.event()` with `@channel.stream()` and explicitly open it
  in each client. Regenerate the SDK and deploy both sides together. The
  [migration guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.37.0/docs/24-upgrading.md#websocket-channels)
  covers stream IDs, cancellation, delivery and shared readers.
- Rename `@router.binary_stream(path)` to `@router.stream(path)`. Binary
  framing, upload and duplex options, and `@router.socket(path)` are unchanged.
- Remove the WebRTC integration: `fastapi_canon.integrations.webrtc`, the
  `webrtc` and `aiortc` extras, the `fastapi-canon webrtc` command and generator,
  the `webrtc` contract kind and WebRTC sessions in the TypeScript `app-sdk`.
  Stay on 0.36.0 or use a dedicated media library; see the
  [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.37.0/docs/24-upgrading.md#upgrade-to-0370).

### Fixed

- RPC methods can share an `Error` in overlapping `raises=` lists without
  triggering a duplicate code error when mounting the channel
  ([#325](https://github.com/mathisarends/fastapi-canon/issues/325)).

## 0.36.0 - 2026-12-12

### Breaking changes

- [Regenerate the Python app SDK](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.36.0/docs/24-upgrading.md#upgrade-to-0360).
  Pass `uuid.UUID` and timezone-aware `datetime.datetime` for OpenAPI `uuid`
  and `date-time` fields. Remove manual response parsing. Invalid values and
  timestamps without an offset now fail validation. The wire format is unchanged
  ([#319](https://github.com/mathisarends/fastapi-canon/issues/319),
  [#320](https://github.com/mathisarends/fastapi-canon/issues/320)).

## 0.35.0 - 2026-12-12

### Added

- Generate an async Python `app-sdk` with typed HTTP, SSE and WebSocket RPC
  methods under the same feature names as TypeScript
  ([#315](https://github.com/mathisarends/fastapi-canon/issues/315)).
- Select HTTP and SSE operations with `include-tags` in either language.
  See the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.35.0/docs/24-upgrading.md#upgrade-to-0350).

## 0.34.1 - 2026-12-09

### Fixed

- The TypeScript `app-sdk` shows named parameters and concrete return types for
  unary RPC calls and message streams on shared and dedicated connections.
  Regenerate the SDK to update its declarations.
  ([#311](https://github.com/mathisarends/fastapi-canon/issues/311))

## 0.34.0 - 2026-12-09

### Breaking changes

See the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.34.0/docs/24-upgrading.md#upgrade-to-0340).

- `app-sdk` models require the tag of each discriminated union member, as the
  standalone `websockets` client does, so `Extract<Event, { type: "opened" }>`
  selects that member ([#305](https://github.com/mathisarends/fastapi-canon/issues/305)).
  Add the tag where TypeScript code builds such a model. Python models no longer
  need to list the tag as required to get usable unions.
- With RPC operations, `app-sdk` reserves the exports `RpcConnectOptions` and
  `RpcClientError`. Rename a colliding model with `model-names`.

### Added

- Mark an RPC channel
  [`connection="dedicated"`](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.34.0/docs/integrations/websockets/01-services.md)
  when its server state lives as long as the connection, such as a terminal
  ([#304](https://github.com/mathisarends/fastapi-canon/issues/304)). OpenRPC
  names its namespace in `x-rpc-session`, and `app-sdk` offers its operations
  only on a session from `api.terminal.connect({ reconnect, signal })`, with
  `state`, `closed` and `close()`.
- The `app-sdk` package root exports `RpcClientError`.

### Fixed

- After the shared `app-sdk` RPC connection closes for good, the next call
  opens a new one instead of failing.

## 0.33.0 - 2026-12-08

### Breaking changes

See the [upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.33.0/docs/24-upgrading.md#upgrade-to-0330).

- `app-sdk` generates one class per namespace, such as `ChannelsApi` in
  `src/features/channels.ts`, whose methods read like their requests
  (`this.http.get("/channels", options)`)
  ([#299](https://github.com/mathisarends/fastapi-canon/issues/299)). Call
  methods on their namespace (`api.channels.list()`) instead of destructuring
  them. Rename operations called `http`, `signal`, `sse`, `rpc` or `media`
  inside a feature with `operation-names`.

### Changed

- `app-sdk` HTTP methods accept undeclared success statuses and decode bodies by
  the operation's declared media types.

### Fixed

- `app-sdk` packages with RPC sockets or binary streams type-check with
  TypeScript 6, which the generated package now pins
  ([#298](https://github.com/mathisarends/fastapi-canon/issues/298)).

## Older releases

See the [changelog up to 0.32.0](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.32.0/CHANGELOG.md).
