# Changelog

All notable changes to `fastapi-canon` are documented in this file.

## Unreleased

### Breaking changes

- In tests, omit `headers=`, `query_params=` and `params` of `InMemorySocket` and
  `WebSocketTestClient` instead of passing `None`. They now default to an empty mapping.
- Add the `Composition` prefix to WebSocket entries in `exclude_success`, log filters
  and dashboards. WebSocket log records, `canon.websocket.route`, `WS` span names and
  `scope.endpoint.path` now carry the full route template, as HTTP records do.
- Register an APP provider for an `asyncio.Event` subclass passed as `wakeup=`. Replace
  `wakeup=asyncio.Event` and other classes with such a subclass. Canon rejects them
  when you declare the handler.
- Rerun `fastapi-canon check errors src --strict --require-complete`. It now
  [checks](docs/07-error-checking.md#transports) message streams, binary streams,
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

### Added

- `seconds=`, `poll_seconds=` and `concurrency=` of `Background` accept a function
  with injected APP services. Return `None` to
  [leave the handler off](docs/13-background.md#read-options-from-settings).
- `check composition --app` warns with `canon.logging.W001` when an `exclude_success`
  entry matches no route of the built app.
- `check errors` notes an operation's own `raises=` entries that no analyzed path
  raises as `CAN004`.
- Record a reviewed `check errors` finding under
  [`[[checks.errors.reviewed]]`](docs/07-error-checking.md#reviewed-findings).
  An entry that matches no finding of a complete operation fails the run.
- `inspect_app(app)` and `fastapi-canon inspect` list the
  [gates of each operation](docs/23-checks-and-diagnostics.md#test-which-operations-are-public),
  WebSocket operations and MCP mounts with their authentication state.
- Composition checks warn when an `Error` maps a broad built-in exception, when root
  gates do not cover the MCP mount and when a message stream keeps a database session open.
- Pass optional secrets to `Redaction(secrets=[...])` directly. `None` is skipped.
- Let a [custom SDK factory](docs/10-observability.md#tracing) take the composition's
  `Service` and pass `service_resource(service)` to its providers, so spans and logs
  share one identity.
- Read `uninstrumented_ports` of each feature in `inspect_app(app)` or
  `fastapi-canon inspect` to find your provided classes with `async` methods that have
  no instrumentation. It is `None` without `telemetry=`.
- Wrap a test in `async with running(app) as services:` from `fastapi_canon.testing`
  to [run the app and resolve its services](docs/05-composition.md#testing).
  `services.request(identity)` opens a REQUEST scope with the values of your gates.
- Replace what a gate returns with `composition.override(signed_in.returning(user))`.
- Read a message stream in tests with
  [`WebSocketTestClient.stream()`](docs/integrations/websockets/13-transports.md#test-the-application).

### Changed

- Canon's own checks run on Smelt 0.34.0. Applications need no changes.

### Fixed

- A message stream's `finally` block runs before its injected services close when the
  stream is cancelled, a send fails or a payload is invalid.
- An SSE handler's `finally` block runs before its `Depends` resources close when the
  client disconnects.
- `wakeup=` with an `asyncio.Event` subclass wakes the handler. Canon resolves the
  instance that request handlers inject.

## 0.44.0 - 2026-12-23

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0440).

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
  [replace the RPC names](docs/integrations/websockets/11-migration.md#replace-rpc-names). Generated
  `Rpc*` types are now `WebSocket*`, `rpc` options and packages are `websocket`
  and OpenRPC extensions use `x-canon-*` instead of `x-rpc-*`. Generation rejects
  contracts with `x-rpc-*`, including request metadata.
- Regenerate WebSocket clients. Rename TypeScript schemas or client classes
  that collide with generated exports such as `WebSocketOptions`. In an app SDK,
  set `model-names` to rename a schema without changing the contract.
- Update tools that use `inspect --rpc`, the `rpc.request` log event or the
  `canon.websocket.rpc.*` metrics to the
  [new names](docs/integrations/websockets/11-migration.md#replace-rpc-names).
- Read message streams from `namespace.streams` instead of `.subscriptions`.
  Move binary handlers and content types to `@router.stream(path)`. Namespace
  decorators now reject them at declaration time.
- Update `inspect --websockets --format json` consumers to schema version 2.
  Read `kind` to distinguish `namespace`, `socket` and `binary_stream` mounts.
  Read message stream names from `streams`.

### Added

- Pass your application's secrets to `Redaction(secrets=[...])` to
  [mask them everywhere in the logs](docs/10-observability.md#protect-application-events),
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

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0430).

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
  [replacements](docs/24-upgrading.md#update-websocket-applications).
- Re-export OpenRPC documents and regenerate Python and TypeScript clients.
  Update consumers of `x-rpckit-*` to `x-canon-*` for `sockets`, `binary-streams`,
  `transport`, `protocol` and `code`. Read `x-canon-problem-schema` in place of
  `x-rpckit-details-schema`. Commit the new `.canon-websockets-sdk.json` in place of
  `.rpcgen/manifest.json`.
  See the [WebSocket migration guide](docs/integrations/websockets/11-migration.md).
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
- Declare WebSocket failures as [`Error`](docs/integrations/websockets/07-errors.md) in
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
  [replacements](docs/24-upgrading.md#update-websocket-applications). Serving RPC
  without FastAPI is no longer supported.
- Replace `context=` on `WebSocket`, `@router.socket`, `@router.stream` and in
  `WebSocketOptions` with a gate that returns the value. Replace `ConnectionExpiry` with
  `@authenticated(expires_at=...)` or `connection.expire_at(timestamp)`. Follow the
  [replacements](docs/24-upgrading.md#update-websocket-applications).
- Remove `dependencies=` from `WebSocket`, `@router.socket` and `@router.stream`. Use
  `requires=` for checks and
  [`Router(dependencies=...)`](docs/integrations/websockets/01-services.md#capacity-across-connections)
  for setup and cleanup. Router dependencies run before the gates of a mount, so move
  those gates to `requires=` on the router.
- Namespaces passed in `namespaces=` now inherit the
  [errors](docs/integrations/websockets/07-errors.md#share-errors) in the socket's
  `raises=`. Regenerate contracts and clients, and handle the added error codes.
- Remove `drain=` from sockets and mounts. Inject the application's drain with
  [`Inject[Drain]`](docs/integrations/websockets/03-connections-and-events.md#draining-connections)
  and remove your own `RpcDrain` provider and shutdown code. A `Composition` now closes
  open WebSockets when the app shuts down. WebSocket routes need a `Composition`.
- `fastapi_canon.websockets` exports only what handlers, settings and middleware use.
  Import `WebSocket` and `WebSocketNamespace` from `fastapi_canon`, drop the `Rpc` prefix
  from the remaining names and read `scope.outcome.code` in place of `.error_code`.
  Apply the [rename list](docs/24-upgrading.md#update-websocket-applications).
- In tests, replace `RpcTestClient` and `RpcTestStream` with `WebSocketTestClient`. Pass
  the composed app to it and to `InMemorySocketFactory`, and drop their other server
  options. Entering a client whose handshake is refused raises `HandshakeRejected`.
- In WebSocket middleware, read `scope.outcome.status` and `scope.outcome.code` in place
  of `scope.outcome.rejection`.
- Generate every client with `fastapi-canon generate` and export contracts with
  `contracts export`. The `sse` and `websockets` commands are gone, together with
  `rpcgen.toml` and `[tool.fastapi-canon.sse]`. Move their settings to
  [targets](docs/24-upgrading.md#move-standalone-clients-to-generate), pass
  `base_url` to `connect()` in place of `host` and regenerate the clients.
- Build every app with `Composition`. `ErrorRegistry` and `install_openapi_contracts`
  are internal. Declare errors with `Feature(errors=...)` or
  [`Router(include=..., raises=...)`](docs/24-upgrading.md#assemble-with-composition).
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
  See the [upgrade guide](docs/24-upgrading.md#update-log-context).
- Replace `logs.activate(service=...)` with `activate_logging(logs, service=...)`
  and `logs.uvicorn_config(service=...)` with `uvicorn_config(logs, service=...)`.
  Import both from `fastapi_canon.logging`.

### Added

- Return a class from [`@gate`](docs/05-composition.md#access-gates) to supply the
  checked value through `Inject[T]` on every transport. RPC gates supply a new value
  for each call.
- Catch `fastapi_canon.errors.CanonError` for any Canon failure, or a
  [narrower type](docs/24-upgrading.md#update-exception-handling) such as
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

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0420).

- Replace `from fastapi_canon import APIRouter` with
  `from fastapi_canon import Router`. Rename Canon constructor calls and type
  annotations to `Router`. Keep `fastapi.APIRouter` unchanged.
- Replace integration lists with [named settings](docs/05-composition.md#integrations).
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

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0410).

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
  See [observability](docs/10-observability.md).

### Added

- [`Composition.run()`](docs/05-composition.md#outside-the-app) runs a registered
  async use case in a fresh request scope from a script or CLI command.

- Register an async callable use case `T` once and use `Inject[Scoped[T]]` for a
  [fresh request scope per call](docs/09-database.md#short-scopes-for-workers-and-streams).
  `Composition` supplies the wrapper unless you provide it explicitly.

### Fixed

- `fastapi-canon generate --diff` now names files that differ only in line
  endings and reports the expected LF format. [Keep LF on checkout](docs/06-codegen.md#run)
  to avoid repeated drift in CI.

## 0.40.0 - 2026-12-20

### Breaking changes

- Regenerate the [Python app SDK](docs/06-codegen.md#one-python-package)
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
  `/{id}`. See [WebSocket migration](docs/24-upgrading.md#websocket-endpoints).

- Update wrappers that mirror `Composition`, `Composition.for_test` or
  `ContractSelection` to accept `bundles=`. Keep passing `prefix=` and
  `router_factory=` by keyword. Signature introspection now exposes these
  options through typed `**routing`. Call `for_test` with at least one feature
  or bundle.

- [Database](docs/09-database.md) validates feature tables without Alembic.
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
  [SQLite tests](docs/09-database.md#isolated-tests). Give each table a unique
  name across the selected schemas.

- [Background shutdown](docs/13-background.md#failures-and-shutdown) now gives
  all groups a shared five seconds to finish deliveries and periodic passes.
  For immediate cancellation, pass `background=BackgroundOptions(grace_seconds=0)`
  to `build()` or `grace_seconds=0` to `run_background()` or `group.run()`.

- `check errors` now follows `APIRouter(include=[child])`. Check inherited
  gates and dependencies for newly reported errors before enabling strict CI.
- Replace `Workers` with `Background`, `.worker()` with `.task()`,
  `Feature(workers=...)` with `Feature(background=...)` and `run_workers()` with
  `run_background()`. Handlers start with FastAPI by default. Remove
  `workers=True` and [set `background=False` in API-only processes](docs/24-upgrading.md#upgrade-to-0400).
- Unexpected RPC failures always return `-32603` with `internal_error`.
  Catch `RpcRemoteError` for these failures, including on methods with Canon
  error declarations. Remove checks for `ProblemError` with `internal_server_error`
  from this RPC fallback. Keep handling declared problems as before.
- `Composition.build()` now leaves process-wide logging untouched. Run tests
  inside `with TestClient(app):` to activate logging. Handle configuration
  conflicts at lifespan startup and use the same settings for concurrent apps.

### Added

- Route events from an application source to typed
  [background handlers](docs/13-background.md) with `@background.on(EventType)`.

- Group related features with [`Bundle`](docs/05-composition.md#bundles).
  Select bundles for tests, contract export and Python or TypeScript
  `app-sdk` targets using `include-bundles`.

- Inspect owners and foreign keys offline with `fastapi-canon db tables`.
  Use `Database.for_test()` for isolated SQLite or PostgreSQL tests. Pass
  `sqlite_advisory_locks="ignore"` to run SQLite tests without advisory locks.

- Register [`@webrtc` endpoints](docs/11-webrtc.md) on features to signal an
  application-owned peer. Use `WebRTC` to customize ICE servers and timeouts.
  Endpoints inherit the composition's shared prefix and root router gates.
- Custom [integrations](docs/05-composition.md#integrations) can set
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
  [logger filters and socket binding entry points](docs/24-upgrading.md#transports).
- Remove `WebSocketPolicy`, the interim `WebSocketOptions` and their router
  arguments. Share access checks through `requires=` and pass transport settings
  [at each mount](docs/20-routers.md#share-websocket-connection-options).
  Drop the `Rpc` prefix from
  [twelve transport types](docs/24-upgrading.md#websocket-imports-and-router-options).
- Remove `strict_errors=`. Declare public application errors with `raises=`.
  Undeclared RPC errors now become `internal_error`. For custom `resolver=`,
  `hooks=`, `before_accept=` or `error_mapper=`, use `CanonWebSocketRouter`.
- Configured structured access logging and OpenTelemetry now cover Canon
  WebSockets automatically. Remove redundant telemetry middleware from mounts.
- `Error` requires keyword arguments. Replace the first positional argument or
  `exception=` with `error=`, as in `Error(error=Missing, status=404, code="missing")`.
  Update [wrappers and class patterns](docs/24-upgrading.md#error-mappings).
- Regenerate Python SSE clients. Handle declared HTTP problems with
  `isinstance(error.problem, YourProblem)` and catch `ProtocolError` for
  [invalid declared responses](docs/integrations/sse/01-clients.md#http-error-contracts).
- Replace `authenticated(User, error=login_required)` with a typed
  [`@authenticated(error=login_required)`](docs/05-composition.md#access-gates)
  function returning `User`. Move credential extraction into this function and
  remove the Dishka provider for `User`. Reuse the result with `Inject[User]`.
- Replace `APIRouter(policy=RouterPolicy(...))` with `requires=` for access
  checks and pass `dependencies=` and `raises=` directly to the router.
  Update consumers of `inspect_app()` to recognize `router.requires` and
  `operation.requires` in place of `router.policy` for gate declarations.
- Forward `requires=` and `raises=` in wrappers around Canon WebSocket routes
  and channel mounts. Forward `requires=` on RPC methods and message streams,
  and `raises=` on gate decorators. Keep native WebSockets on a separate router.
  [Shared gates](docs/20-routers.md#protect-websocket-operations) check connections,
  calls and subscription opens. Move HTTP-only errors with unsupported handshake
  statuses off mixed routers.
- Register missing Dishka bindings for message streams and RPC gates before
  building the app. Preflight now checks these alongside RPC method dependencies.
- Standalone RPC servers use the default Canon problem URI for declared errors
  without an explicit type. Handle the declared code instead of an internal error.

### Added

- Set `expires_at=` on [`@authenticated`](docs/integrations/websockets/03-connections-and-events.md#authentication-and-credential-expiry)
  to close WebSockets when credentials expire.
- Enable [structured logging](docs/10-observability.md#structured-logging)
  with `logging=Logging(service="tasks")`. Application events and HTTP access
  records share a request ID returned in `X-Request-ID`.
- Declare [workers](https://github.com/mathisarends/fastapi-canon/blob/8b389bcde2ebbb998c4fcdae971927c633c3e9f5/docs/13-workers.md) on features and opt into FastAPI
  lifespan execution or run them in a separate process.
- [Short scopes](docs/09-database.md#authenticated-streams) opened with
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
- [Regenerate Python and TypeScript app SDKs](docs/24-upgrading.md#upgrade-to-0380).
  Catch the SDK's `TransportError` for HTTP connection failures. Resolve model
  name conflicts with `model-names` and rename Python clients called
  `ClientAuth` or `AuthContext` with `client-name`. TypeScript code that calls
  `ClientAuth.getCredentials` directly must now handle an absent callback.

### Added

- Protect HTTP routes and SSE admission with [access gates](docs/05-composition.md#access-gates).
  Share a Dishka identity with `authenticated()` and combine `@gate` checks
  with `requires=` on routers and operations.
- Set a shared path prefix on `Composition` and mount several
  [routers or WebSocket channels](docs/20-routers.md) in one call.
- Share credential renewal across HTTP, SSE and RPC in
  [application SDKs](docs/06-codegen.md). Browser clients accept same-origin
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
  [migration guide](docs/24-upgrading.md#websocket-channels)
  covers stream IDs, cancellation, delivery and shared readers.
- Rename `@router.binary_stream(path)` to `@router.stream(path)`. Binary
  framing, upload and duplex options, and `@router.socket(path)` are unchanged.
- Remove the WebRTC integration: `fastapi_canon.integrations.webrtc`, the
  `webrtc` and `aiortc` extras, the `fastapi-canon webrtc` command and generator,
  the `webrtc` contract kind and WebRTC sessions in the TypeScript `app-sdk`.
  Stay on 0.36.0 or use a dedicated media library; see the
  [upgrade guide](docs/24-upgrading.md#upgrade-to-0370).

### Fixed

- RPC methods can share an `Error` in overlapping `raises=` lists without
  triggering a duplicate code error when mounting the channel
  ([#325](https://github.com/mathisarends/fastapi-canon/issues/325)).

## 0.36.0 - 2026-12-12

### Breaking changes

- [Regenerate the Python app SDK](docs/24-upgrading.md#upgrade-to-0360).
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
  See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0350).

## 0.34.1 - 2026-12-09

### Fixed

- The TypeScript `app-sdk` shows named parameters and concrete return types for
  unary RPC calls and message streams on shared and dedicated connections.
  Regenerate the SDK to update its declarations.
  ([#311](https://github.com/mathisarends/fastapi-canon/issues/311))

## 0.34.0 - 2026-12-09

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0340).

- `app-sdk` models require the tag of each discriminated union member, as the
  standalone `websockets` client does, so `Extract<Event, { type: "opened" }>`
  selects that member ([#305](https://github.com/mathisarends/fastapi-canon/issues/305)).
  Add the tag where TypeScript code builds such a model. Python models no longer
  need to list the tag as required to get usable unions.
- With RPC operations, `app-sdk` reserves the exports `RpcConnectOptions` and
  `RpcClientError`. Rename a colliding model with `model-names`.

### Added

- Mark an RPC channel
  [`connection="dedicated"`](docs/integrations/websockets/01-services.md#dedicated-connections)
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

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0330).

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
