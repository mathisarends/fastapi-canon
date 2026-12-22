# 24. Upgrading

Apply the steps between your installed and target versions, oldest first.
For older releases, follow the linked guides for complete instructions.

## Update WebSocket applications

Follow the [WebSocket migration steps](integrations/websockets/11-migration.md#update-websocket-namespaces-and-clients)
for namespaces, clients and telemetry filters.

Then replace:

| Previous | Replacement |
| --- | --- |
| `CanonWebSocketRouter(path, namespaces=...)` | `WebSocket(path)` in `Feature(sockets=...)` or `router.include_websocket(socket)` |
| `router.stream(...)` and `router.socket(...)` on it | [`@router.stream`](integrations/websockets/04-streams.md) and [`@router.socket`](integrations/websockets/05-sockets.md) on a Canon `Router` |
| `RpcError` subclass, `RpcErrorBinding` | [`Error`](integrations/websockets/07-errors.md) with `extensions=` for typed fields |
| `rejects=`, `closes=`, `rejections=`, `error_mapper=` | [`raises=`](integrations/websockets/03-connections-and-events.md#report-connection-failures) |
| `raise RpcReject(...)` | Raise a domain exception that `raises=` declares |
| `before_accept=` | A `yield` dependency in [`dependencies=`](integrations/websockets/01-services.md#capacity-across-connections) |
| `hooks=` | [`Depends` in the context function](integrations/websockets/06-dependencies.md#split-a-context-function) |
| `resolver=`, `Dishka()`, `serve_websocket()` | `Feature(providers=...)` and `Composition` |
| `serve=` | `@router.socket` with `Inject[Socket]` |
| `drain=` | [`Inject[Drain]`](integrations/websockets/03-connections-and-events.md#draining-connections). Remove your shutdown drain. |
| `app.include_router(router)` with WebSockets | `Composition(features=[Feature(name="tasks", routers=[router])]).build(app)` |
| `router.contract(...)` | [`export_contracts(app)`](22-contracts.md) |
| `namespace.create_server(...)` | [`WebSocketTestClient(app, path)`](integrations/websockets/13-transports.md#test-the-application) |

Then check clients, dashboards and tests:

- Read `error.data.problem.code` and the problem's fields in place of `error.data.code`
  and `error.data.details`. The numeric code of declared errors is always `-32000`.
- Compare close reasons with `code` instead of the title.
  Status 429 and 503 close with 1013, other server errors with 1011.
- Expect the declared status and Problem Details from refused WebSocket and WebRTC
  handshakes.
- In context functions, use `Inject[T]` instead of `FromDishka[T]`. Handlers can inject
  the context, but not the values of its dependencies.
- In middleware, read `scope.outcome.status` and `.code` instead of `.rejection`.
- Pass the composed app to the in-memory test clients. A refused handshake raises
  `HandshakeRejected` when you enter the client.

Import `WebSocket` and `WebSocketNamespace` from `fastapi_canon` only. In
`fastapi_canon.websockets`, drop the `Rpc` prefix from `RpcConnectionClose` and the
scope and outcome types. These names change further:

| Previous name | New name |
| --- | --- |
| `RpcMiddlewareLike` | `Middleware` |
| `RpcStateError` | `fastapi_canon.errors.CanonStateError` |
| `raise RpcStreamClose(...)` | `await connection.close(code, reason=...)` |
| `outcome.error_code` | `outcome.code` |
| `RpcTestClient`, `RpcTestStream` | `WebSocketTestClient` |
| `RpcTestHandshakeRejected` | `HandshakeRejected` |
| `RpcTestError` | `CallFailed` |
| `RpcTestConnectionClosed` | `SocketClosed` |

## Update exception handling

Existing `ValueError` and `RuntimeError` handlers keep working. To handle one
failure, catch its exception. `fastapi_canon.errors.CanonError` covers all.

| Failure | Exception |
| --- | --- |
| Migration revision or schema check | `MigrationError` from `fastapi_canon.integrations.database` |
| Schema cleanup after tests | `SchemaCleanupError` from `fastapi_canon.integrations.database` |
| Client generation | `GenerationError` from `fastapi_canon.codegen` |
| Missing optional dependency | `MissingDependencyError` from `fastapi_canon.errors` |

## Activate logging with functions

In workers, commands and Uvicorn startup, pass your `Logging` settings to
`activate_logging` and `uvicorn_config`.

```python
from fastapi_canon.logging import Logging, activate_logging, uvicorn_config

logs = Logging()
with activate_logging(logs, service="worker"):
    run_worker()

log_config = uvicorn_config(logs, service="api")
```

## Update log context

With `Logging`, requests, WebSocket connections and background jobs no longer
inherit structlog context variables from the code that started them. Move constant
values to `Logging(fields=...)` and bind request values in the application's
middleware or dependencies. Accept `job_name` and `job_id` in background records.

## Upgrade to 0.42.0

### Rename Canon routers

Import `Router` from `fastapi_canon` and update constructor calls and type
annotations. If you also use FastAPI routers, you can drop the import alias.

```python
from fastapi import APIRouter
from fastapi_canon import Router

legacy = APIRouter()
router = Router(prefix="/projects", include=[legacy])
```

### Integration settings

Import `FeatureIntegrations` and `AppIntegrations` from `fastapi_canon.integrations`.
Replace lists passed to `integrations=` with the corresponding
[settings](05-composition.md#integrations).

| Previous entry | Feature setting | Application setting |
| --- | --- | --- |
| `Tables(Order, Line)` | `tables=[Order, Line]` | `database=db` |
| `instrument(Service, expected=errors)` | `instrumentation=[Instrumentation(port=Service, expected=errors)]` | `telemetry=Telemetry()` |
| `McpMount(...)` | `mcp=[mount]` | `mcp=Mcp()` |
| `@webrtc` session | `webrtc=[session]` | `webrtc=WebRTC(...)` for custom settings |
| Custom integration | `custom=[part]` | `custom=[integration]` |

Import `Instrumentation` from `fastapi_canon.integrations.opentelemetry`.
Split grouped ports into one declaration per port, keeping `expected=` and
`component=` on each. Use `spec.port` wherever you read `spec.ports` and iterate
over the declarations as needed.

In `for_test()`, omit `integrations=` to inherit settings or pass
`AppIntegrations()` to disable them all. Read `feature.integrations.parts` and
`composition.integrations.enabled` when iterating over registrations.

## Upgrade to 0.41.0

Move the service name from `Logging(service=...)` and `console(service_name=...)`
to `Composition(service=...)`. Keep only the integrations you use.

```python
from fastapi_canon import Composition
from fastapi_canon.integrations.opentelemetry import Telemetry, console
from fastapi_canon.logging import Logging

composition = Composition(
    service="tasks",
    logging=Logging(),
    integrations=[Telemetry(sdk=console())],
)
```

- Allow `service_instance_id` in JSON logs. Canon masks common credentials and
  formatted exception text in its output. Use `Logging(include_extra=["attempt"])`
  to retain selected [Python log fields](10-observability.md#protect-application-events).
- Accept a nullable `service` object with `name`, `version` and `environment` in
  `inspect_app()` and `fastapi-canon inspect --format json` results.
- Forward `service=` in wrappers around `ProviderContext`, `IntegrationContext`
  and `Telemetry.provider`. Keep custom SDK factories free of arguments.

## Upgrade to 0.40.0

### Python clients and composition

Set `package` to the full Python import path, such as `acme.projects_client`.
Run `uv run fastapi-canon generate` and replace the entire
[Python app SDK](06-codegen.md#one-python-package).

If you wrap `Composition`, `Composition.for_test` or `ContractSelection`,
forward `bundles=`. Keep passing `prefix=` and `router_factory=` by keyword.
Select at least one feature or bundle in `for_test()`.

### Database schemas and tests

[Database](09-database.md) now checks feature tables even without migrations.
Resolve duplicate owners and missing foreign keys, and share one naming
convention. For partial deployments, pass the full set of table-owning features
as `Database(schema_features=...)`.

Review proposed table removals. Repeat `--allow-drop-table NAME` for each
approved table or pass `allow_drop_tables=["notes", "sales.drafts"]` to
`AlembicMigrations.revision()`. Use schema-qualified names when reported.

Allow temporary file writes for SQLite tests. To use named schemas, pass
`Database.for_test(flatten_schemas=True)` and choose unique table names.
Close PostgreSQL transactions before [test teardown](09-database.md#isolated-tests).

### WebSocket endpoints

Move the path from `router.include_channel` to `WebSocket`. Replace the
channel's `namespace=` with `default_namespace=` and keep the existing handler
decorators. Register the socket after declaring its handlers.

```python
from fastapi_canon import Feature, WebSocket

socket = WebSocket("/ws", default_namespace="tasks", requires=signed_in)


@socket.method()
async def count() -> int:
    return 3


tasks = Feature(name="tasks", sockets=[socket])
```

- To keep a router's prefix and gates, replace `router.include_channel` with
  `router.include_websocket(socket)` and keep `Feature(routers=[router])`.
- Remove unmatched braces from RPC paths. For example, change `/{id}}` to
  `/{id}`.
- For `CanonWebSocketRouter.socket`, pass the endpoint's channels with
  `router.socket(socket.path, channels=socket.channels)`.
- Use `socket.namespace("projects")` alongside `default_namespace="tasks"`
  for `projects.rename`. Use `socket.namespace("tasks.projects")` if the
  existing name is `tasks.projects.rename`.
- Replace `include_channels` with one `WebSocket("/ws")` and
  [`socket.namespace("tasks")`](04-websockets.md#share-a-socket-across-namespaces)
  for each group. For existing reusable groups import `WebSocketChannel` from
  `fastapi_canon.websockets` and pass `channels=[tasks, projects]` to `WebSocket`.
- Move connection options to `WebSocket`. Use `raises=` for shared errors. Keep the
  same path, namespace and endpoint name to preserve generated clients.
- If you also use FastAPI's connection type, import it as
  `from fastapi import WebSocket as FastAPIWebSocket`.

### Background handlers

Replace `Workers` with [`Background`](13-background.md). Rename
`@workers.worker()` to `@background.task()`, `Feature(workers=...)` to
`Feature(background=...)` and `run_workers()` to `run_background()`.
Keep `.every()` and `.consume()`.

Registered handlers now start automatically with the FastAPI lifespan.
Remove `workers=True`. Pass `background=False` in API-only processes,
including tests that must keep real consumers stopped.

[Background groups](13-background.md#failures-and-shutdown) now share five
seconds to finish running deliveries and periodic passes during shutdown.
To retain immediate cancellation, pass `background=BackgroundOptions(grace_seconds=0)`
to `build()` or `grace_seconds=0` to `run_background()` or `group.run()`.

### Logging, RPC errors and route checks

- Activate [structured logging](10-observability.md#structured-logging) in tests
  with `with TestClient(app):`. Logging conflicts now surface at lifespan startup.
  Use the same settings for apps running concurrently in one process.
- Catch `RpcRemoteError` for unexpected RPC failures (`-32603`, `internal_error`),
  even on methods with `raises=`. Keep `ProblemError` for declared problems.
- Rerun `check errors` before enabling strict CI. It now follows
  `APIRouter(include=[child])`, including inherited gates and dependencies.

## Upgrade to 0.39.0

Refresh your lockfile to include structlog. If you wrap `Composition`, forward
the new keyword-only `logging=` argument. Existing `request_logging=True` calls
keep using your handlers.

### Transports

Remove the `sse` and `websockets` extras. The base install requires
`pydantic>=2.11.2,<3`, `pydantic-core>=2.33` and `typing-extensions>=4.12.2`. Keep `[codegen]` for client generation.

```python
from fastapi_canon import APIRouter, WebSocketChannel
from fastapi_canon.websockets import Socket

router = APIRouter()
```

Replace the prefixes `fastapi_canon.integrations.websockets` and
`fastapi_canon.integrations.sse` with `fastapi_canon.websockets` and
`fastapi_canon.sse`. Use the same change for logger filters and the
`fastapi_canon.websockets.socket_bindings` entry point group.
Existing SSE routes still use `fastapi.sse.EventSourceResponse`.

### WebSocket imports and router options

Remove `websocket_policy=WebSocketPolicy(...)` and the interim
`websocket=WebSocketOptions(...)` from `APIRouter`. Remove reads of
`router.websocket_policy` or `router.websocket_options` and calls to `extend()`.
Native `@router.websocket` remains available on routers without gates.

| Previous setting | Replacement |
| --- | --- |
| Authentication, permissions, Origin checks | [`requires=`](20-routers.md#protect-websocket-operations) on the router or mount |
| Credential expiry via a context | [`@authenticated(error=..., expires_at=lambda login: login.expires_at)`](integrations/websockets/03-connections-and-events.md#authentication-and-credential-expiry) |
| Shared connection settings | Pass [`context=`, `middleware=` or `limits=`](20-routers.md#share-websocket-connection-options) to each mount. Included routers inherit gates only for access control. |
| `strict_errors=` | Remove the flag. Declare errors with `raises=` on methods and streams. |
| `hooks=`, `resolver=`, `before_accept=`, `error_mapper=` | See the [current replacements](#update-websocket-applications) |

With structured access logging or OpenTelemetry enabled, Canon instruments
WebSockets automatically. Remove duplicate telemetry setup on mounts.
An explicit WebSocket telemetry middleware takes precedence.

Drop the `Rpc` prefix from `RpcSocket`, `RpcSocketMessage`, `RpcSocketProtocol`,
`RpcMessageType`, `RpcConnection`, `RpcConnectionExpiry`, `RpcLimits`,
`RpcBinaryInput`, `RpcBinaryOutput` and `RpcMiddleware`.

### Error mappings

Pass the exception class by keyword in every [error mapping](02-errors.md):

| Before | After |
| --- | --- |
| `Error(ProjectMissing, status=404, code="project_missing")` | `Error(error=ProjectMissing, status=404, code="project_missing")` |
| `exception=` in calls, wrappers and `dataclasses.replace()` | `error=` |
| `case Error(exception=exc)` | `case Error(error=exc)` |

Reading `mapping.exception` still works.

Regenerate Python SSE clients. When opening a stream, branch on
`isinstance(error.problem, YourProblem)` for known HTTP problems.
Catch `ProtocolError` when a declared response fails schema validation.

### Access gates

- Move the authentication provider into a typed
  [`@authenticated(error=...)`](05-composition.md#access-gates) function.
  Remove the binding for its return type. Keep injecting that type with `Inject[T]`.
- Replace `policy=` and `RouterPolicy` with `requires=`, `dependencies=` and
  `raises=` directly on `APIRouter`. Use `router_factory` for application defaults.
- Replace `WebSocketPolicy.rejects` and `.rejections` with `raises=` on each mount and
  `requires=` for shared [access checks](20-routers.md#protect-websocket-operations).

## Upgrade to 0.38.0

If you use a custom root router, build your app with 0.38.0 before deploying.
Canon now checks `Inject[T]` dependencies inherited
from `router_factory`. Register any missing `T` in a feature's Dishka provider
at `Scope.REQUEST` or a longer lifetime.

If your factory only sets a prefix, you can simplify it to
`Composition(features=features, prefix="/api/v1")`. For a custom policy, keep
`router_factory` and set the prefix there. Wrappers should forward `prefix=` to
`Composition`, `include=` to `APIRouter` and `requires=` to routers and HTTP
decorators. [Access gates](05-composition.md#access-gates) are optional.

### Regenerate application SDKs

Run `uv run fastapi-canon generate` for Python and TypeScript. Commit the
updated runtime and `.canon-app-sdk.json` together. Its new `operations` map
links each operation to its generated method.

- If an exported model conflicts with `ClientAuth`, `AuthContext` or
  `TransportError`, set an alias on the affected target, for example
  `model-names = { TransportError = "ApiTransportError" }`, and update imports.
  If your Python client class is named `ClientAuth` or `AuthContext`, change
  `client-name` on that target too.
- Catch `TransportError` from the generated package for HTTP connection failures.
  Inspect `__cause__` in Python or `cause` in TypeScript for the original error.
  Keep catching `ProblemError` for Canon problem responses.
- If you call the TypeScript credential callback yourself, use
  `await auth.getCredentials?.(context)`. An auth provider can now supply
  only `onCredentialsExpired`.

## Upgrade to 0.37.0

Canon 0.37.0 no longer includes WebRTC. Stay on 0.36.0 or move media
sessions to a dedicated WebRTC library or service; a Canon HTTP route can still
issue its session tokens with typed errors.

- Remove the `webrtc` and `aiortc` extras, `fastapi_canon.integrations.webrtc`
  imports and `fastapi-canon webrtc` commands.
- Delete `generator = "webrtc"` targets, `rtc:` operation names and
  `contracts/webrtc.json`, then regenerate the TypeScript `app-sdk`. It no
  longer exports `RtcError` or accepts the `rtc` option, and
  `AuthContext.transport` no longer includes `"webrtc"`.

### WebSocket channels

| Before | Now |
| --- | --- |
| `fastapi_canon.integrations.websockets.RpcChannel` | Import `WebSocketChannel` from the same module |
| `@channel.event()` | `@channel.stream()`, opened explicitly by the client |
| `@router.binary_stream("/screencast")` | `@router.stream("/screencast")` with the same options |

Keep `@channel.method()`, `router.include_channel(...)` and `@router.socket(path)`.
Binary endpoints keep their URLs, framing, content types and transfer directions.

For former events:

- Annotate the generator with `AsyncIterator[T]`.
- Remove `payload=`, `buffer=`, `overflow=` and `on_error=` from the declaration
  and `close_when_events_complete=` from the mount.
- Remove imports of `RpcEventOverflow` and `RpcEventErrorPolicy`, and the
  `notification_dropped` middleware callback.
- Handle errors on the iterator. The channel stays open when a stream ends.
- If only the newest value matters, drop older ones in your source.
- Replace `channel.events` with `channel.subscriptions` and
  `protocol.notifications` with `protocol.subscriptions`.

Regenerate clients and upgrade them with the server. A parameterless stream
can stay open for the entire session.

Each open creates an independent source. For shared state, close it when
the last reader leaves and refresh the snapshot after reconnecting.
Custom clients now use `x-rpc-streams` in OpenRPC, call `tasks.updated.open`,
match `streamId` on payloads and terminal messages, and send
`tasks.updated.cancel` to stop early. See [message streams](integrations/websockets/02-message-streams.md).

## Upgrade to 0.36.0

Regenerate the Python `app-sdk` with `uv run fastapi-canon generate`.
Use these types in models and in HTTP and SSE calls.

| OpenAPI string format | Python type |
| --- | --- |
| `uuid` | `uuid.UUID` |
| `date-time` | Timezone-aware `datetime.datetime` |

Remove manual parsing from response handlers. Use RFC 3339 timestamps with
seconds and an offset or `Z` on the wire. Naive datetimes fail validation.
Plain strings and TypeScript calls stay the same.

## Upgrade to 0.35.0

Existing targets keep working. To add Python, copy the
[Python target](06-codegen.md#configure), choose a new output directory and
regenerate. Install the [client dependencies](06-codegen.md#one-python-package).
If you set `include-tags`, update callers of omitted HTTP and SSE methods.

## Upgrade to 0.34.1

Regenerate your TypeScript client to see named RPC parameters and concrete
return types. Existing calls keep working.

## Upgrade to 0.34.0

Regenerate your TypeScript `app-sdk`. Where TypeScript code builds a member of
a discriminated union, add its tag, such as `type: "opened"`. If generation
reports a collision on `RpcConnectOptions` or `RpcClientError`, rename the
model with [`model-names`](06-codegen.md#names).

## Upgrade to 0.33.0

Regenerate your TypeScript `app-sdk`. Call methods on their namespace, such as
`api.channels.list()`. To pass a method as a callback, use
`() => api.channels.list()`. If generation reports a collision on `http`,
`signal`, `sse`, `rpc` or `media`, rename the operation with
[`operation-names`](06-codegen.md#names).

## Upgrade to 0.32.0

- If you install the `aiortc` extra, remove any `cryptography==51.0.0` pin and
  refresh your lockfile. This version can cause WebRTC DTLS handshake timeouts.
- Regenerate your TypeScript SSE and RPC clients to use
  [`problemFrom(error)`](06-codegen.md#errors-in-clients).

## Upgrade to 0.31.0

- Install FastMCP 4.2 or newer in the 4.x series with the `mcp` extra.
- With `Mcp(mask_error_details=True)`, create every mounted server with
  `mask_error_details=True`.

## Upgrade to 0.30.0

- Import `RpcEventErrorPolicy` from `fastapi_canon.integrations.websockets`.
  Replace `on_error="close"` with `on_error=RpcEventErrorPolicy.CLOSE` and omit
  `on_error="continue"` to keep the default.
- RPC responses and message-stream frames can overtake pending events. Carry
  a revision in both payloads when clients need to correlate them. Each event
  has a separate buffer per connection. Review `RpcLimits.max_queue_size` and
  set `buffer=` for individual events as needed. See
  [event delivery](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.30.0/docs/integrations/websockets/03-connections-and-events.md#push-typed-events).
- If a custom `final_providers()` rebinds a dependency, remove the duplicate
  binding or wrap it with a Dishka decorator. Put integration bindings that
  callers need to replace in `providers()` so `Composition.override()` can
  replace them.
- Move any worker or CLI error mappings from the HTTP router factory to a
  feature's `errors=`. `Composition.container()` skips the HTTP router factory
  and exception-handler checks.
- Run `uv run fastapi-canon skill install` to install the renamed skill. Then
  remove the old `build-canon-backend` directories under `.agents/skills/` and
  `.claude/skills/`. Run `fastapi-canon explain CANON-030-SKILL-NAME` for the
  CLI migration instructions.

## Upgrade to 0.29.0

- Upgrade to FastAPI 0.165+ and Starlette 1.6+. Check form defaults,
  JSON `null` and extra fields in parameter models.
- Replace `@router.sse` with [GET or POST routes](03-streaming.md) using
  `response_class=EventSourceResponse`. Give each method its own operation ID.
  Replace `StreamOptions` with `APIRouteOptions`. Remove stale SSE diagnostic
  allowances and empty allowance files.
- Declare `RpcChannel(namespace="tasks")`, register handlers, then call
  `router.include_channel(tasks, path="/{project_id}/rpc")`. Replace `path_model`
  with `Annotated[T, Path()]` parameters matching each placeholder.
  Move raw sockets to `@router.socket`. See [WebSocket routing](04-websockets.md).
- Replace `RpcModel` with `BaseModel` and configure aliases and extra fields
  explicitly. Give each input a unique flat key. Regenerate clients.
  Omit `params` to use a model default. Passing `{}` triggers validation.
- Import `Inject` from `fastapi_canon` and FastAPI socket adapters from
  `fastapi_canon.integrations.websockets.adapters.fastapi`.
- Handle oversized requests as 413 problems. Run
  `fastapi-canon check errors src --strict` and review any `CAN003` findings.

See the [full 0.29.0 examples](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0290).
From 0.30.0, look up individual changes with
`fastapi-canon explain CANON-029-NATIVE-SSE-ROUTES`.

## Upgrade to 0.28.0

Run `fastapi-canon check composition --app module:app --fail-on warning`.
For `canon.contracts.W001`, declare a [binary response](08-file-transfers.md#downloads)
or `CanonResponse.empty(status=200)`. See the [full guide](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0280)
for streamed uploads and telemetry setup.

## Upgrade to 0.27.0

Pass a fresh factory to `check composition --app` or use `check_app(app)`
for a shared app. Rerun `fastapi-canon check errors src --strict --require-complete`
and declare errors from inherited dependencies. Regenerate TypeScript clients
to use [credential renewal](integrations/websockets/08-clients.md#lazy-connections-and-multiple-servers).

## Upgrade to 0.26.0

Read merged errors from `feature.error_registry`. Keep one Dishka binding
per dependency and replace it with `Composition.override()`. Pass SDK cleanup
to `Telemetry(shutdown=...)`. List composition middleware outermost first.
[Full guide for 0.26.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0260)

## Upgrade to 0.25.0

Move `database.feature` out of `features` and add `database` to `integrations`.
Remove the `name` argument from `Database`. Regenerate multi-method streams and call the
appropriate `_get` or `_post` method. Review provider order in custom integrations.
[Full guide for 0.25.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0250)

## Upgrade to 0.24.0

Use [public imports](21-public-api.md) and `python -m fastapi_canon check errors src`.
Rename duration arguments such as `timeout` to `timeout_seconds`. In generator
TOML use `timeout-seconds`. Set an explicit error title to preserve its wording.
[Full guide for 0.24.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0240)

## Upgrade to 0.23.0

Pass generator fields and `RouteContext` arguments by name. Use
`dataclasses.fields()` for slotted records. Copy `event.attributes` before
editing it and compare live scopes by identity.
[Full guide for 0.23.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0230)

## Upgrade to 0.22.0

Replace `TransactionLocks` with `AcquireTransactionLock` and `BindingLanguage`
with `ClientLanguage`. Move public WebSockets to a router without `websocket_policy`.
[Full guide for 0.22.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0220)

## Upgrade to 0.21.0

Move optional services to `integrations=`. Keep feature checks synchronous
and free of side effects. Use relative POSIX paths for generated files.
Restore a corrupt `.rpcgen/manifest.json` from version control or regenerate
in a fresh directory. Preserve handwritten files.
[Full guide for 0.21.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0210)

## Upgrade to 0.20.0

Upgrade FastAPI to at least 0.143.1. Use `ContractKind` in Python exports.
Regenerate SSE clients and call dotted methods as `client.projects.events(...)`.
Rerun strict error checks across all application roots.
[Full guide for 0.20.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0200)

## Upgrade to 0.19.0

Run `fastapi-canon check errors src --strict --require-complete` and
declare escaping errors in inherited RPC methods. Review unresolved CAN003 paths.
[Full guide for 0.19.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0190)

## Upgrade to 0.18.0

For ASGI tests, configure dependencies and authentication on the app and
enter its lifespan. Replace `RpcTestError` dictionary keys with problem IDs.
Review strict SSE diagnostics before adding allowances.
[Full guide for 0.18.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0180)

## Upgrade to 0.17.0

[Migrate codegen to version 2](#codegen-version-1-to-2). Rerun strict
error checks and declare newly reported exceptions before enabling them in CI.
[Full guide for 0.17.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0170)

## Upgrade to 0.16.0

Replace `composition.apply(app)` with `app = composition.build(app)`.
Move router policy to `router_factory` and combine `stream_raises` with `raises`.
Regenerate both clients and review operation IDs and dependency lifetimes.
[Full guide for 0.16.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0160)

## Upgrade to 0.15.0

Replace `@channel.subscription()` with `@channel.stream()` and
`max_subscriptions` with `max_streams`. Regenerate both clients with the server.
Await TypeScript streams and use `async with` in Python.
[Full guide for 0.15.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0150)

## Upgrade to 0.14.0

Install the [database extras](09-database.md) you need. If deployment
owns migration checks, run `fastapi-canon db check` there before disabling
startup checks. Supply an explicit revision for downgrades.
[Full guide for 0.14.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0140)

## Upgrade to 0.13.0

Pass `features=` by name. Follow the [WebSocket migration](integrations/websockets/11-migration.md).
Open a separate `ServiceScope` for streams and background work. Review
request logging and per-call trace queries.
[Full guide for 0.13.0](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md#upgrade-to-0130)

## Installation

If you still depend on `fastapi-streams` or `fastapi-rpckit`, replace them with
the [extras](21-public-api.md#package-and-dependencies) you use. Rename the old
`streams` extra to `sse`. Canon has no replacement for `fastapi-webrtc`.

```console
uv add "fastapi-canon[sse,websockets]"
uv add --dev "fastapi-canon[codegen]"
```

Install the selected HTTP backend and `websockets` in Python projects that use
the generated clients.

## Python imports

| Earlier import | Current import |
| --- | --- |
| `fastapi_streams` | `fastapi_canon.integrations.sse` |
| `fastapi_rpckit` | `fastapi_canon.integrations.websockets` |
| `fastapi_rpckit.integrations` | `fastapi_canon.integrations.websockets.adapters` |

For routes, use [`EventSourceResponse`](03-streaming.md) or
[`APIRouter.include_channel()`](04-websockets.md).

## Commands

Replace `canon` with `fastapi-canon` in scripts and CI. Move SSE settings to
`[tool.fastapi-canon.sse]` and keep `rpcgen.toml` for standalone RPC clients.
Register socket bindings under
`fastapi_canon.integrations.websockets.socket_bindings`.
Regenerate clients to update their manifests.

## Codegen version 1 to 2

1. Replace `sources`, `identities`, `names` and combined targets with the
   [version-2 configuration](06-codegen.md#configure). Choose `app-sdk` per
   language or keep separate transport clients and your own HTTP generator.
2. Use fresh output directories. Version 2 ignores `.canon-codegen.json`.
   Review the old generated files before deleting them.
3. Update model imports, connection handling and error checks. Replace
   `.safe()` with [exception handling](06-codegen.md#errors-in-clients).
   The [migration example](../examples/canonical_errors/README.md#replace-a-version-1-sdk-consumer)
   shows how to share a pool and handle errors across standalone clients.
4. Update CI to read per-step JSON reports. Exported schemas no longer carry
   `x-canon-model-id` or `x-canon-model-name`. Application JSON Schema IDs
   and the wire protocol stay unchanged.
