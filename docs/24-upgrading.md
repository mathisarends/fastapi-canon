# 24. Upgrading

## Update an application

1. Apply the [router changes](../CHANGELOG.md#routers-and-features).
   Replace `auth=` on MCP operations with [`requires=`](12-mcp.md#authentication).
   Keep `Mcp(auth=...)` for endpoint authentication.
2. Update [check commands](../CHANGELOG.md#commands-and-check-reports) and
   [SDK targets](../CHANGELOG.md#sdk-targets-and-files). Keep old manifests
   through the first generation.
3. Check the app and regenerate. `generate --check` exits 1 on drift.

   ```console
   fastapi-canon check composition --app app.main:app
   fastapi-canon check errors src --fail-on warning --require-complete
   fastapi-canon generate --check --diff
   fastapi-canon generate
   ```

4. Use [camelCase in TypeScript](06-codegen.md#one-typescript-package)
   and `aclose()` in Python. Catch [`ApiError`](06-codegen.md#errors-in-clients)
   and compare `error.code` with the [server codes](02-errors.md#built-in-errors).

## From 0.31 or later

| Area | Before | Now |
| --- | --- | --- |
| Feature | `errors=`, `mcp=`, `background=` | [`raises=`, `mcp_mounts=`, `jobs=`](05-composition.md#integrations) |
| WebRTC | `@webrtc(path)`, `Feature(webrtc=[video])` | [`@router.webrtc(path)`](11-webrtc.md), `Feature(routers=[router])` |
| Viewer | `Feature.name` | Set `Router(namespace=...)` and regenerate |
| Decorators | Bare decorators, positional names | [Call decorators and use `name=`](20-routers.md#operation-names) |
| Wrappers | `*Options` TypedDicts | [`*Kwargs`](20-routers.md#typed-http-options) |
| HTTP | `router.include_routers(a, b, tags=["shared"])` | `Router(include=[a, b], tags=["shared"])` |
| HTTP | `APIRouter` from `fastapi_canon` | `Router` |
| Imports | `error.Error`, `contracts.export_contracts` | Import `Error` and `export_contracts` from `fastapi_canon`, `ErrorConfigurationError` from `fastapi_canon.errors` |
| HTTP | `Error(Missing, ...)`, `exception=` | `Error(error=Missing, ...)` |
| HTTP | `policy=RouterPolicy(...)` | `requires=`, `dependencies=` and `raises=` on the router |
| HTTP | `authenticated(error=...)` | [`@authenticated(denied=...)`](05-composition.md#access-gates) returning `User` |
| HTTP | `ErrorRegistry(errors=[...]).install(app)` | `Feature(raises=[...])` and `Composition(errors=ErrorOptions(...))` |
| HTTP | `registry.responses(error)` on a FastAPI router | [`Router(include=[router], raises=[error])`](20-routers.md#include-a-fastapi-router) |
| HTTP | `install_openapi_contracts(app)` | Remove the call |
| HTTP | A `@gate()` function without a return annotation | `-> bool` or the class it returns |
| HTTP | `schema=` on `CanonResponse.binary()` and `.stream()` | `CanonResponse(media_type=..., schema=..., description=...)` |
| Composition | `integrations=[Database(...)]`, `AppIntegrations(database=db)` | `database=db`, likewise `telemetry=`, `mcp=` and `webrtc=` |
| Composition | Your own entries, `custom=[item]` | `integrations=[item]` |
| Composition | `feature.integrations.parts`, `composition.integrations.enabled` | `feature.all_integrations`, `composition.all_integrations` |
| Database | `integrations=[Tables(Order, Line)]`, `FeatureIntegrations(tables=[...])` | `tables=[Order, Line]` on `Feature` |
| Telemetry | `Telemetry(tracer_provider=t)`, `OpenTelemetry()` | `Telemetry(sdk=SdkProviders(tracer_provider=t))`, `Telemetry().websocket_middleware()` |
| Telemetry | `instrument(A, B, expected=errors)` | `instrumentation=[Instrumentation(A, expected=errors), Instrumentation(B, expected=errors)]` |
| Logging | `Logging(service="tasks")`, `console(service_name="tasks")` | `Composition(service="tasks")` |
| Logging | `activate_logging(logs, service=name)`, `logs.uvicorn_config(service=name)` | [`logs.activate(name)`](10-observability.md#workers-and-commands), `uvicorn_config(logs, service=name)` |
| Background | `Workers`, `@workers.worker()`, `Feature(workers=...)`, `run_workers()` | `Background`, `@background.task()`, `Feature(jobs=...)`, `run_background()` |
| Background | `workers=True` | `build(app, background=False)` for API-only processes |
| MCP | `integrations=[McpMount(...)]`, `Inject` from `fastapi_canon.integrations.mcp` | `mcp_mounts=[McpMount(...)]` on `Feature`, `Inject` from `fastapi_canon` |
| MCP | `Mcp(cache_ttl=60)` | `Mcp(cache_ttl_seconds=60)` |
| MCP | `McpServer`, `@server.tool` | [`@router.mcp.tool()`](#move-mcp-tools-onto-routers) on a `Router`; `FastMCP` in `McpMount` |
| Install | The `sse` and `websockets` extras | Remove them. Both ship by default. |
| Clients | `sse` and `websockets` commands, `rpcgen.toml` | [`fastapi-canon generate`](#move-standalone-clients-to-generate) |
| Clients | A short `package` on a Python target | The full import path, such as `acme.projects_client` |
| WebSockets | `RpcChannel`, `WebSocketChannel`, `include_channel()`, `CanonWebSocketRouter` | [`Router` and `WebSocket`](#update-websocket-applications) |
| WebSockets | `WebSocketNamespace`, `Feature(sockets=...)`, `router.include_websocket()` | [`@router.ws.method()` and `Router(websocket=...)`](#move-websocket-operations-onto-routers) |
| WebSockets | `WebSocket(path, connection="dedicated")` | [`WebSocket(path, session=True)`](integrations/websockets/01-methods-and-namespaces.md#session-connections) |

Then regenerate contracts and clients and
[replace the RPC names](integrations/websockets/11-migration.md#replace-rpc-names).

Update your Smelt rules too. Rules that match `fastapi_canon.APIRouter` silently stop
matching.

## From 0.28 or earlier

Apply these rows, then the table above. With WebSockets, skip the renames in
between and [replace the standalone server API](integrations/websockets/11-migration.md#replace-the-standalone-server-api).

| Before | Now |
| --- | --- |
| `CanonRouter` | `Router` |
| `composition.apply(app)` | `composition.build(app)` |
| `python -m fastapi_canon.check_error_contracts src` | `fastapi-canon check errors src` |
| `@channel.event()` | `@tasks.ws.stream()` on a router, [opened by the client](integrations/websockets/02-message-streams.md) |
| `RpcError` subclass with `rpc_code` | [`Error`](integrations/websockets/07-errors.md) in `raises=`. The numeric code is always `-32000`. |

## Move WebSocket operations onto routers

Apply the [replacements](integrations/websockets/11-migration.md#move-operations-onto-routers), then:

- Keep paths and operation names to preserve generated clients.
- Router `requires=` runs [for each call or at the handshake](20-routers.md#protect-websocket-operations),
  and operations inherit router `raises=`.

## Move MCP tools onto routers

Apply the [replacements](../CHANGELOG.md#0460---2026-12-25) for `McpServer`, then:

- Keep only plain `FastMCP` servers in `McpMount`. Their tools cannot use
  `Inject[T]` or `raises=`.
- Connect tests that used `Client(server)` to
  [the app's `/mcp`](12-mcp.md#test-a-tool) and call tools by their exposed
  names, such as `portfolio_get_portfolio`.

## Upgrade to 0.47.0

[Migrate](../CHANGELOG.md#0470---2026-12-25) and [regenerate](#update-an-application).

## Upgrade to 0.46.0

Apply the [breaking changes](../CHANGELOG.md#0460---2026-12-25), then
[check and regenerate](#update-an-application).

## Upgrade to 0.45.0

Apply the [breaking changes](../CHANGELOG.md#0450---2026-12-24) and run the
commands above. In generated clients, catch `HttpError` for HTTP error responses,
`TransportError` for connection failures and `ApiError` for both.

## Upgrade to 0.44.0

Review [log and WebSocket changes](../CHANGELOG.md#0440---2026-12-23).

`for_test()` inherits omitted integrations. Disable the production database explicitly.

```python
composition.for_test(features=["tasks"], database=None, telemetry=Telemetry.disabled())
```

Pass `integrations=[]` to disable your own.

## Upgrade to 0.43.0

Apply the [breaking changes](../CHANGELOG.md#0430---2026-12-22) for the transports
you use. After updating the server and [client targets](#move-standalone-clients-to-generate),
regenerate your clients.

```console
fastapi-canon generate --config fastapi-canon.toml
```

Include `contracts/webrtc.json` in offline [viewer builds](11-webrtc.md#watch-from-typescript). Pass path and query inputs together.

### Update WebSocket applications

Follow the [WebSocket migration steps](integrations/websockets/11-migration.md#update-websocket-namespaces-and-clients)
for namespaces, clients and telemetry filters.

Then replace:

| Previous | Replacement |
| --- | --- |
| `CanonWebSocketRouter(path, namespaces=...)` | [`Router(websocket=WebSocket(path))`](20-routers.md#give-a-router-its-own-websocket) |
| `WebSocket(path, default_namespace="tasks")`, `socket.namespace("tasks")` | `tasks = Router(namespace="tasks")` |
| `@socket.method()`, `@socket.stream()` | `@tasks.ws.method()`, `@tasks.ws.stream()`. Omit `namespace=` for names without a prefix. |
| `group.include_namespace(tasks)` | `Router(namespace="group.tasks")`, included in the `group` router |
| `router.stream(...)` and `router.socket(...)` on it | [`@router.stream(path)`](integrations/websockets/04-binary-streams.md) and [`@router.socket(path)`](integrations/websockets/05-sockets.md) on a Canon `Router` |
| `RpcError` subclass, `RpcErrorBinding` | [`Error`](integrations/websockets/07-errors.md) with `extensions=` for typed fields |
| `rejects=`, `closes=`, `rejections=`, `error_mapper=` | [`raises=`](integrations/websockets/03-connections-and-lifecycle.md#report-connection-failures) |
| `raise RpcReject(...)` | Raise a domain exception that `raises=` declares |
| `before_accept=` | A [gate](05-composition.md#access-gates) in `requires=`, or a `yield` dependency in [`Router(dependencies=...)`](integrations/websockets/01-methods-and-namespaces.md#capacity-across-connections) |
| `dependencies=` on `WebSocket`, `@router.socket(path)` and `@router.stream(path)` | `requires=` for checks. [`Router(dependencies=...)`](integrations/websockets/01-methods-and-namespaces.md#capacity-across-connections) for setup and cleanup, with the connection's gates moved to `Router(requires=...)`. |
| `context=` | [A gate that returns the value](integrations/websockets/06-dependency-injection.md#dishka), in `requires=` |
| `ConnectionExpiry` | [`@authenticated(expires_at=...)`](integrations/websockets/03-connections-and-lifecycle.md#authentication-and-credential-expiry), or `connection.expire_at(timestamp)` in a handler |
| `hooks=` | `Depends` in a [gate](05-composition.md#access-gates) |
| `resolver=`, `Dishka()`, `serve_websocket()` | `Feature(providers=...)` and `Composition` |
| `serve=` | `@router.socket(path)` with `Inject[Socket]` |
| `drain=` | [`Inject[Drain]`](integrations/websockets/03-connections-and-lifecycle.md#draining-connections). Remove your shutdown drain. |
| `app.include_router(router)` with WebSockets | `Composition(features=[Feature(name="tasks", routers=[router])]).build(app)` |
| `router.contract(...)` | [`export_contracts(app)`](22-contracts.md) |
| `namespace.create_server(...)` | [`WebSocketTestClient(app, path)`](integrations/websockets/13-deployment-and-testing.md#test-the-application) |

Then check clients, dashboards and tests:

- Read `error.data.problem.code` and the problem's fields in place of `error.data.code`
  and `error.data.details`. The numeric code of declared errors is always `-32000`.
- Compare close reasons with `code` instead of the title.
  Status 429 and 503 close with 1013, other server errors with 1011.
- Expect the declared status and Problem Details from refused WebSocket and WebRTC
  handshakes.
- Turn a context function into a gate with `@gate(raises=[...])`. Read headers, cookies
  and query parameters from an `HTTPConnection` argument. Use `Inject[T]` instead of
  `FromDishka[T]`. Handlers can inject the value, but not the values of its dependencies.
- In middleware, read `scope.outcome.status` and `.code` instead of `.rejection`.
- Pass the composed app to the in-memory test clients. A refused handshake raises
  `HandshakeRejected` when you enter the client.

Import `WebSocket` from `fastapi_canon` only. In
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

### Assemble with Composition

Build every app with [`Composition`](05-composition.md) and apply the
[HTTP rows](#from-031-or-later).

### Move standalone clients to generate

`fastapi-canon generate` replaces the `sse` and `websockets` commands. Move their
settings to `fastapi-canon.toml`. Replace a `generator` of `sse` or `websockets`
with `transports = ["sse"]` or `["websocket"]`. See the
[SSE](integrations/sse/02-codegen.md#export-and-generate) and
[WebSocket](integrations/websockets/08-clients.md#generate) examples.

| Previous command | Replacement |
| --- | --- |
| `sse sync`, `sse generate`, `websockets generate` | `generate` |
| `sse check`, `--check` | `generate --check` |
| `sse schema`, `websockets schema` | [`contracts export`](22-contracts.md#cli) |

| Previous setting | Replacement |
| --- | --- |
| `app` or `source` | `app` under `[codegen]`. Omit it to read saved contracts. |
| `schema` or `[contract] output` | `contracts/openapi.json` and `contracts/openrpc.json` |
| `[[clients]]` | `[codegen.targets.NAME]` |
| `client_name` | `client-name` (defaults to Python `ApiClient` or TypeScript `Client`) |
| `--include-operation` | `include-operations = [...]` |
| `[contract]` keys `base_url`, `variables` and `servers` | Client base URL and `websocket.connections` |
| `extra_files`, `extra_exports` | Your own module next to the client |
| `with_transport`, `transport_module` | Remove. Every client includes the transport. |
| `api_root`, `api_names` | Remove. Method names decide the namespaces. |

Delete `rpcgen.toml` and the old contract file, then commit the regenerated clients.

### Update exception handling

Catch [`ConfigurationError`](21-public-api.md#canon-exceptions) for invalid declarations and `CanonError` for all Canon failures.

| Failure | Exception |
| --- | --- |
| Migration revision or schema check | `MigrationError` from `fastapi_canon.integrations.database` |
| Schema cleanup after tests | `SchemaCleanupError` from `fastapi_canon.integrations.database` |
| Client generation | `GenerationError` from `fastapi_canon.codegen` |
| Missing optional dependency | `MissingDependencyError` from `fastapi_canon.errors` |

### Update log context

With `Logging`, requests, WebSocket connections and background jobs no longer
inherit structlog context variables from the code that started them. Move constant
values to `Logging(fields=...)` and bind request values in the application's
middleware or dependencies. Accept `job_name` and `job_id` in background records.

## Upgrade to 0.42.0

Keep `fastapi.APIRouter` unchanged. Give each instrumented port its own
`Instrumentation` entry with its `expected=` and `component=`, and read
`spec.port` in place of `spec.ports`.

## Upgrade to 0.41.0

- Allow `service_instance_id` in JSON logs. Canon masks common credentials and
  formatted exception text in its output. Use `Logging(include_extra=["attempt"])`
  to retain selected [Python log fields](10-observability.md#protect-application-events).
- Accept a nullable `service` object with `name`, `version` and `environment` in
  `inspect_app()` and `fastapi-canon inspect --format json` results.
- Forward `service=` in wrappers around `ProviderContext`, `IntegrationContext`
  and `Telemetry.provider`. SDK factories may accept `Service`.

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

### WebSocket connections

Move the path from `router.include_channel` to `Router(websocket=WebSocket(path))`
and declare the handlers on that router, as in
[the current replacements](#update-websocket-applications).

- Remove unmatched braces from RPC paths. For example, change `/{id}}` to
  `/{id}`.
- Use `Router(namespace="projects")` for `projects.rename` and
  `Router(namespace="tasks.projects")` if the existing name is
  `tasks.projects.rename`.
- Replace `include_channels` with one router that includes every group.
- Keep the same path, namespace and connection name to preserve generated clients.
- If you also use FastAPI's connection type, import it as
  `from fastapi import WebSocket as FastAPIWebSocket`.

### Background handlers

Registered [handlers](13-background.md) now start with the FastAPI lifespan.
Pass `background=False` in API-only processes, including tests that must keep
real consumers stopped.

[Background groups](13-background.md#failures-and-shutdown) now share five
seconds to finish running deliveries and periodic passes during shutdown.
To retain immediate cancellation, pass `background=BackgroundOptions(grace_seconds=0)`
to `build()` or `grace_seconds=0` to `run_background()` or `group.run()`.

### Logging, RPC errors and route checks

- Activate [structured logging](10-observability.md#structured-logging) in tests
  with `with TestClient(app):`. Logging conflicts now surface at lifespan startup.
  Use the same settings for apps running concurrently in one process.
- Catch `WebSocketRemoteError` for unexpected RPC failures (`-32603`, `internal_error`),
  even on methods with `raises=`. Keep `ProblemError` for declared problems.
- Rerun `check errors` before enabling strict CI. It now follows
  `Router(include=[child])`, including inherited gates and dependencies.

## Upgrade to 0.39.0

Refresh your lockfile to include structlog. If you wrap `Composition`, forward
the new keyword-only `logging=` argument.

### Transports

The base install requires `pydantic>=2.11.2,<3`, `pydantic-core>=2.33` and
`typing-extensions>=4.12.2`. Keep `[codegen]` for client generation.

Replace the prefixes `fastapi_canon.integrations.websockets` and
`fastapi_canon.integrations.sse` with `fastapi_canon.websockets` and
`fastapi_canon.sse`. Use the same change for logger filters and the
`fastapi_canon.websockets.socket_bindings` entry point group.
Existing SSE routes still use `fastapi.sse.EventSourceResponse`.

### WebSocket imports and router options

Remove `websocket_policy=WebSocketPolicy(...)`, `websocket=WebSocketOptions(...)`,
`router.websocket_policy`, `router.websocket_options` and `extend()`.
Native `@router.websocket` remains available on routers without gates.

| Previous setting | Replacement |
| --- | --- |
| Authentication, permissions, Origin checks | [`requires=`](20-routers.md#protect-websocket-operations) on the router or connection |
| Credential expiry via a context | [`@authenticated(denied=..., expires_at=lambda login: login.expires_at)`](integrations/websockets/03-connections-and-lifecycle.md#authentication-and-credential-expiry) |
| Shared connection settings | Pass [`middleware=` or `limits=`](20-routers.md#share-websocket-connection-options) to each connection. Included routers inherit gates only for access control. |
| `strict_errors=` | Remove the flag. Declare errors with `raises=` on methods and streams. |
| `hooks=`, `resolver=`, `before_accept=`, `error_mapper=` | See the [current replacements](#update-websocket-applications) |

Remove duplicate WebSocket logging and telemetry setup.

Drop the `Rpc` prefix from `RpcSocket`, `RpcSocketMessage`, `RpcSocketProtocol`,
`RpcConnection`, `RpcLimits`, `RpcBinaryInput`, `RpcBinaryOutput` and `RpcMiddleware`.
Replace `RpcMessageType` with a `TextSocket` or `BinarySocket` annotation.

### Error mappings

Use `error=` in wrappers, `dataclasses.replace()` and `case Error(error=exc)`
too. Read `mapping.error` instead of `mapping.exception`.

Regenerate Python SSE clients. When opening a stream, branch on
`isinstance(error.problem, YourProblem)` for known HTTP problems.
Catch `ProtocolError` when a declared response fails schema validation.

### Access gates

- Move credential extraction into the
  [`@authenticated`](05-composition.md#access-gates) function. Remove the
  binding for its return type. Keep injecting that type with `Inject[T]`.
- Use `router_factory` for application defaults that `RouterPolicy` set.
- Replace `WebSocketPolicy.rejects` and `.rejections` with `raises=` on each connection and
  `requires=` for shared [access checks](20-routers.md#protect-websocket-operations).

## Upgrade to 0.38.0

If you use a custom root router, build your app with 0.38.0 before deploying.
Canon now checks `Inject[T]` dependencies inherited
from `router_factory`. Register any missing `T` in a feature's Dishka provider
at `Scope.REQUEST` or a longer lifetime.

If your factory only sets a prefix, you can simplify it to
`Composition(features=features, prefix="/api/v1")`. For a custom policy, keep
`router_factory` and set the prefix there. Wrappers should forward `prefix=` to
`Composition`, `include=` to `Router` and `requires=` to routers and HTTP
decorators.

### Regenerate application SDKs

Run `uv run fastapi-canon generate` for Python and TypeScript. Commit the
updated runtime and `.canon-app-sdk.json` together.

- If an exported model conflicts with `ClientAuth`, `AuthContext` or
  `TransportError`, set an alias on the affected target, for example
  `model-names = { TransportError = "ApiTransportError" }`, and update imports.
  If your Python client class is named `ClientAuth` or `AuthContext`, change
  `client-name` on that target too.
- Catch `TransportError` from the generated package for HTTP connection failures.
  Inspect `__cause__` in Python or `cause` in TypeScript for the original error.
  Keep catching `ProblemError` for Canon problem responses.
- If you call the TypeScript credential callback yourself, use
  `await auth.getCredentials?.(context)`.

## Upgrade to 0.37.0

- Remove the `webrtc` and `aiortc` extras and `fastapi-canon webrtc` commands.
- Delete `generator = "webrtc"` targets and `rtc:` operation names, then
  regenerate the TypeScript `app-sdk`. It no longer exports `RtcError` or
  accepts the `rtc` option.

### WebSocket channels

Rename `@router.binary_stream(path)` to `@router.stream(path)`. Events become
streams that the client opens explicitly.

For former events:

- Annotate the generator with `AsyncIterator[T]`.
- Remove `payload=`, `buffer=`, `overflow=` and `on_error=` from the declaration
  and `close_when_events_complete=` from the mount.
- Remove imports of `RpcEventOverflow` and `RpcEventErrorPolicy`, and the
  `notification_dropped` middleware callback.
- Handle errors on the iterator. The channel stays open when a stream ends.
- If only the newest value matters, drop older ones in your source.
- Replace `channel.events` with [message streams](integrations/websockets/02-message-streams.md).

Regenerate clients and upgrade them with the server. A parameterless stream
can stay open for the entire session.

Each open creates an independent source. For shared state, close it when
the last reader leaves and refresh the snapshot after reconnecting.
Custom clients now use `x-canon-streams` in OpenRPC, call `tasks.updated.open`,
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

## Upgrade to 0.35.0

To add Python, copy the
[Python target](06-codegen.md#configure), choose a new output directory and
regenerate. Install the [client dependencies](06-codegen.md#one-python-package).
If you set `include-tags`, update callers of omitted HTTP and SSE methods.

## Upgrade to 0.34.1

Regenerate your TypeScript client to see named RPC parameters and concrete
return types.

## Upgrade to 0.34.0

Regenerate your TypeScript `app-sdk`. Where TypeScript code builds a member of
a discriminated union, add its tag, such as `type: "opened"`. If generation
reports a collision on `WebSocketOptions` or `WebSocketError`, rename the
model with [`model-names`](06-codegen.md#names).

## Upgrade to 0.33.0

Regenerate your TypeScript `app-sdk`. Call methods on their namespace, such as
`api.channels.list()`. To pass a method as a callback, use
`() => api.channels.list()`. If generation reports a collision on `http`,
`signal`, `sse`, `rpc` or `media`, rename the operation with
[`operation-names`](06-codegen.md#names).

## Upgrade to 0.32.0

- Remove the `aiortc` extra and refresh your lockfile.
- Regenerate your TypeScript SSE and RPC clients to use
  [`problemFrom(error)`](06-codegen.md#errors-in-clients).

## Upgrade to 0.31.0

- Install FastMCP 4.2 or newer in the 4.x series with the `mcp` extra.
- With `Mcp(mask_error_details=True)`, create every mounted server with
  `mask_error_details=True`.

## Upgrade to 0.30.0

- Replace push events with [message streams](integrations/websockets/02-message-streams.md).
  Carry a revision when correlating messages with RPC responses. Choose a
  `stream_queue_size` and `stream_overflow` for the client.
- If a custom `final_providers()` rebinds a dependency, remove the duplicate
  binding or wrap it with a Dishka decorator. Put integration bindings that
  callers need to replace in `providers()` so `Composition.override()` can
  replace them.
- Move any worker or CLI error mappings from the HTTP router factory to a
  feature's `raises=`. `Composition.container()` skips the HTTP router factory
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
  Replace `StreamOptions` with `APIRouteKwargs`. Remove stale SSE diagnostic
  allowances and empty allowance files.
- Register methods on `Router(namespace="tasks", websocket=WebSocket("/{project_id}/rpc"))`.
  Move raw sockets to [`@router.socket(path)`](04-websockets.md).
- Replace `RpcModel` with `BaseModel` and configure aliases and extra fields
  explicitly. Give each input a unique flat key. Regenerate clients.
  Omit `params` to use a model default. Passing `{}` triggers validation.
- Import `Inject` from `fastapi_canon`.
- Handle oversized requests as 413 problems. Run
  `fastapi-canon check errors src --fail-on warning` and review any `CAN003` findings.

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
for a shared app. Rerun `fastapi-canon check errors src --fail-on warning --require-complete`
and declare errors from inherited dependencies. Regenerate TypeScript clients
to use [credential renewal](integrations/websockets/03-connections-and-lifecycle.md#refresh-credentials-in-the-browser).

## Upgrade to 0.26.0 or earlier

Follow the [archived guide](https://github.com/mathisarends/fastapi-canon/blob/ef76483b134ba712ce22f4b58751528cd02e56c4/docs/24-upgrading.md)
up to 0.26.0. Then continue with the steps on this page.

## Installation

If you still depend on `fastapi-streams` or `fastapi-rpckit`, replace them with
`fastapi-canon` and the [extras](21-public-api.md#package-and-dependencies) you
use. The base install includes SSE and WebSockets.
Canon has no replacement for `fastapi-webrtc`.

```console
uv add "fastapi-canon~=0.47.0"
uv add --dev "fastapi-canon[codegen]~=0.47.0"
```

Install the selected HTTP backend and `websockets` in Python projects that use
the generated clients.

## Python imports

| Earlier import | Current import |
| --- | --- |
| `fastapi_streams` | `fastapi_canon.sse` |
| `fastapi_rpckit` | `fastapi_canon.websockets` |

For routes, use [`EventSourceResponse`](03-streaming.md) or
[`@router.ws.method()`](04-websockets.md).

## Commands

Replace `canon` with `fastapi-canon` in scripts and CI. Move SSE and RPC client
settings to [targets of `generate`](#move-standalone-clients-to-generate).
Register socket bindings under
`fastapi_canon.websockets.socket_bindings`.
Regenerate clients to update their manifests.

## Codegen version 1 to 2

1. Replace `sources`, `identities`, `names` and combined targets with the
   [version-2 configuration](06-codegen.md#configure). Use one target per language
   and select `transports`.
2. Use fresh output directories. Version 2 ignores `.canon-codegen.json`.
   Review the old generated files before deleting them.
3. Update model imports, connection handling and error checks. Replace
   `.safe()` with [exception handling](06-codegen.md#errors-in-clients).
   The [migration example](../examples/canonical_errors/README.md#replace-a-version-1-sdk-consumer)
   shows shared connections and errors across transports.
4. Update CI to read per-step JSON reports. Exported schemas no longer carry
   `x-canon-model-id` or `x-canon-model-name`. Application JSON Schema IDs
   and the wire protocol stay unchanged.
