# Changelog

All notable changes to `fastapi-canon` are documented in this file.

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

## 0.32.0 - 2026-12-08

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0320).

- The `aiortc` extra excludes `cryptography` 51.0.0 because WebRTC DTLS
  handshakes can time out. Remove any `cryptography==51.0.0` pin and refresh
  your lockfile when upgrading.

### Added

- Generate an experimental TypeScript application SDK for HTTP, SSE, WebSocket
  RPC and WebRTC with the optional [`app-sdk`](docs/06-codegen.md#one-typescript-package)
  target.
- Support Python 3.15.
- Generated TypeScript SSE and RPC clients export
  [`problemFrom(error)`](docs/06-codegen.md#errors-in-clients) to read a Canon
  problem across clients without depending on their error classes.
- `Composition.for_test(features=[...], integrations=[...])` runs selected
  features, including their contributions to enabled integrations, with all
  feature providers. See [testing selected features](docs/05-composition.md#testing-selected-features).

## 0.31.0 - 2026-12-02

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0310).

- The `mcp` extra requires FastMCP 4.2 or newer in the 4.x series. Update any
  FastMCP 4.1 pin and refresh your lockfile when upgrading.
- `Mcp(mask_error_details=True)` rejects a mounted server that does not mask its
  own errors, because its tools would still expose them. Create every mounted
  server with `mask_error_details=True`.

### Added

- Publish skills alongside a feature's MCP tools with FastMCP's
  [`SkillCatalogProvider`](docs/12-mcp.md#ship-a-skill-with-your-tools).
- `Mcp(request_state_security=...)` lets replicas continue a tool's
  [question to the user](docs/12-mcp.md#ask-the-user).
- `Mcp(cache_ttl=..., cache_scope=...)` and `Mcp(extensions=...)` configure
  client caching and FastMCP server extensions for the
  [MCP endpoint](docs/12-mcp.md#good-to-know).
- Run MCP tools as
  [background tasks](docs/12-mcp.md#run-long-work-in-the-background) with the
  new `mcp-tasks` extra. `McpServer` accepts `task=True`, and `Inject[T]`
  gets a request scope for every run.
- `McpServer(raises=...)` and `@server.tool(raises=...)` send
  [declared errors](docs/12-mcp.md#errors) to the agent as a stable code.
- `Mcp(instructions=..., version=..., icons=..., website_url=...)` describes the
  [MCP endpoint](docs/12-mcp.md#good-to-know) to clients.

### Fixed

- MCP background tools using `Inject[T]` serialize results inside their request
  scope, so a serialization failure rolls back database changes.
- `Mcp(extensions=...)` clones each extension per app and validates registration
  before adding routes.

## 0.30.0 - 2026-11-28

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0300).

- WebSocket `@channel.event()` requires enum members for explicit policies.
  Import `RpcEventErrorPolicy` and `RpcEventOverflow` from
  `fastapi_canon.integrations.websockets`. Replace `on_error="close"` with
  `on_error=RpcEventErrorPolicy.CLOSE` and omit `on_error="continue"` to use
  the default. For the new overflow option, use e.g. `overflow=RpcEventOverflow.LATEST`.
- WebSocket responses and message streams can overtake queued passive events.
  Consumers that need causal ordering across a call and an event should carry
  a revision in both payloads. Budget for a separate buffer per event or set
  `buffer=` explicitly when tuning connection memory.

- A custom integration's `final_providers()` cannot rebind an existing
  dependency. Use a Dishka decorator to wrap it. Declare integration bindings
  that applications need to replace in `providers()` and replace them with
  `Composition.override()`.
- Standalone containers skip the HTTP router factory and exception handlers.
  Declare error mappings needed by CLI or worker providers on a feature.

- **`CANON-030-SKILL-NAME`** — The bundled agent skill is renamed from
  `build-canon-backend` to `fastapi-canon` and installs to
  `.agents/skills/fastapi-canon` and `.claude/skills/fastapi-canon`. Run
  `uv run fastapi-canon skill install`, then delete the old
  `build-canon-backend` directories.

### Changed

- The skill is a short overview that points agents to the installed source
  for details.
- SSE logs identify registered errors missing from a stream's `raises=`.
  Error registry conflicts include both exception classes.

### Added

- WebSocket events accept per-connection overflow policies and buffer sizes.
  Observe discarded updates with `RpcMiddleware.notification_dropped`.

- `fastapi-canon inspect APP --rpc` shows mounted RPC methods and methods
  registered on the source channel after each mount.
- `fastapi-canon explain` accepts the 0.29 migration IDs and `CANON-030-SKILL-NAME`.

### Fixed

- `generate --offline` reads saved contracts only for the selected native
  targets. Unrelated saved contracts no longer block offline generation.

## 0.29.0 - 2026-11-25

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0290).

- **`CANON-029-RPC-WIRE-FIELDS`** — Give RPC input fields distinct flat
  validation names. Add a flat alternative for a nested-only alias or enable
  validation by field name. Regenerate RPC clients for corrected alias,
  notification and socket schemas and whole-model parameter defaults. URL
  path parameters also need a flat name matching a route placeholder.

- **`CANON-029-PROBLEM-URI-DIAGNOSTICS`** — Strict SSE generation no longer
  reports `format: uri-reference` on `type` and `instance` of Canon-generated
  problem schemas, which now carry `x-canon-problem: true`. Remove the
  allowances for those diagnostics; they now fail as stale
  ([#234](https://github.com/mathisarends/fastapi-canon/issues/234)).
- **`CANON-029-FASTAPI-0165`** — Canon requires FastAPI >=0.165 instead of
  >=0.143.1, and the `sse` extra no longer selects its own FastAPI minimum.
  Upgrade FastAPI to 0.165 or newer before upgrading Canon.
- **`CANON-029-NATIVE-SSE-ROUTES`** — `APIRouter.sse()` and `StreamOptions` are
  removed. Declare streams with FastAPI's `response_class=EventSourceResponse`
  on `get()`, `post()` or `api_route()`. Such routes on a Canon `APIRouter` are
  typed Canon streams. Annotate the generator with its concrete event type and
  include `ServerSentEvent` in the item union when yielding it to set SSE fields.
- **`CANON-029-RPC-SIGNATURE-PARAMS`** — RPC methods and message streams read
  params from their signature. A single positional-or-keyword Pydantic model
  parameter is the whole params object. Otherwise named parameters form a
  synthesized model such as `TasksRenameParams` that rejects unknown fields.
  OpenRPC uses Pydantic validation aliases for requests. Regenerate clients.
- **`CANON-029-RPC-MODEL-REMOVED`** — `RpcModel` is removed and wire names
  follow the Pydantic fields as written. Inherit from `BaseModel`, or use the
  alias and validation settings in the upgrade guide to keep camel-case wire
  names and reject unknown fields. Built-in protocol errors such as
  `RpcInvalidParams` are plain models.
- **`CANON-029-RPC-CHANNEL-ROUTING`** — `APIRouter.channel()`,
  `RpcChannel.socket()` are removed. Register handlers before mounting the
  channel with `router.include_channel(channel, path=...)`. Declare sockets
  with `@router.socket()`. Move `namespace=` from either `include_channel()`
  API to the channel declaration. Included channels keep their namespace under
  the parent's. Replace the router mount's `path_model=` with
  `Annotated[T, Path()]` handler parameters. Invalid values reject the handshake
  with 404.
- **`CANON-029-RPC-PATH-DECLARATIONS`** — Operations that share a WebSocket
  path variable must agree on its input alias and constraints. Use the URL
  placeholder as the input name and align the `Path()` declarations
  ([#247](https://github.com/mathisarends/fastapi-canon/issues/247)).
- **`CANON-029-RPC-CHANNEL-NAMESPACE`** — `RpcChannel` takes the namespace only as
  a keyword: `RpcChannel(namespace="tasks")`.
- **`CANON-029-BODY-LIMIT-PROBLEMS`** — With Canon's HTTP exception handling,
  body-limit rejections return a 413 `application/problem+json` response for
  fixed and streamed bodies. Update callers that parsed Starlette's plain-text
  413 when the declared `Content-Length` exceeded the limit
  ([#249](https://github.com/mathisarends/fastapi-canon/issues/249)).
- **`CANON-029-WEBSOCKETS-FACADE`** — `fastapi_canon.integrations.websockets` no
  longer exports `Inject`, `CanonWebSocketRouter`, `FastApiSocket` or
  `serve_websocket`. Import `Inject` from `fastapi_canon` and the adapter types
  from `fastapi_canon.integrations.websockets.adapters.fastapi`.
- **`CANON-029-COMPLETE-ERROR-CHECK`** — `check errors` follows ordinary Python
  instead of reporting it as `CAN003`: library handlers and context managers,
  generic and union annotations, properties, loop elements, `super()`,
  validators, raised factories, deferred generators and coroutines, recursion,
  HTTP connections passed to helpers, every scanned implementation of an
  unbound port, callables passed, stored or provided by Dishka, `ServiceScope`,
  `isinstance` narrowing, child-channel handlers and `RpcError` declarations. Run
  `fastapi-canon check errors src --strict`, then declare or map the newly
  reported errors. Remaining `CAN003` findings name their
  candidates; text and JSON reports rank their root causes. See
  [error checking](docs/07-error-checking.md)
  ([#232](https://github.com/mathisarends/fastapi-canon/issues/232)).

### Added

- Canon routers, operations and `include_router()` accept FastAPI's
  `max_body_size` and `form_limits`. See [request limits](docs/08-file-transfers.md#limits).
- `APIRouter.include_channel(..., close_when_events_complete=True)` closes a
  finite event socket once its sources finish.
- `Composition(outer_middleware=[...])` wraps FastAPI's stack while returning
  the FastAPI app. Use it for CORS on early app-wide upload limit responses.
- The `[contract]` source of `rpcgen.toml` accepts a FastAPI application,
  with `base_url` and `[contract.variables]` for its server URL.
- `check errors` and `check composition` accept repeatable `--config` files,
  one application each, with settings under `[checks.errors]` and
  `[checks.composition]`. `check errors --reference-root` resolves shared
  definitions without adding their routes, catalog entries or providers. See
  [several applications](docs/07-error-checking.md#several-applications)
  ([#231](https://github.com/mathisarends/fastapi-canon/issues/231)).

### Fixed

- Regenerate WebSocket clients to preserve dictionary entries and explicitly
  allowed extra fields. Python clients now accept parameters named `values`
  or `self` and read unions with aliased discriminator fields.
- RPC methods and message streams honor whole-model signature defaults when
  clients omit params. Explicit objects use model validation.
- Typed sockets and binary streams accept aliased URL placeholders.
- Chunked uploads that exceed the limit while middleware reads the body return
  the same 413 problem as fixed-length uploads.
- Standalone RPC schema export preserves adjacent generated SDK files. Give
  each configured client its own output directory.

- OpenRPC keeps request envelopes separate from application payload schemas
  that use the same name. Regenerate affected RPC clients
  ([#257](https://github.com/mathisarends/fastapi-canon/issues/257)).
- RPC `Path(alias=...)` reads the aliased URL placeholder and passes the
  validated value to the handler's Python argument
  ([#260](https://github.com/mathisarends/fastapi-canon/issues/260)).
- OpenRPC exports distinct generated params schemas for RPC operations whose
  names would otherwise produce the same component
  ([#248](https://github.com/mathisarends/fastapi-canon/issues/248)).
- RPC `Path()` parameters can read variables from router inclusion prefixes.
  OpenRPC uses the full mounted paths to distinguish colliding default RPC
  endpoint names ([#251](https://github.com/mathisarends/fastapi-canon/issues/251),
  [#252](https://github.com/mathisarends/fastapi-canon/issues/252)).
- Generated Python RPC clients pass `ty check` without rule overrides.
  Regenerate clients to remove consumer `[[tool.ty.overrides]]` for generated
  files ([#233](https://github.com/mathisarends/fastapi-canon/issues/233)).

### Documentation

- The numbered [learning path](docs/README.md) includes a
  [WebRTC example](https://github.com/mathisarends/fastapi-canon/blob/3901d217da91efd32e4f3c79bfaf1219d9310ea6/docs/11-webrtc.md) with injected admission checks and a
  declared error.
- The [WebSocket authentication example](docs/integrations/websockets/03-connections-and-events.md#authentication-and-credential-expiry)
  shows how to set credential expiry from a typed connection hook.

## 0.28.0 - 2026-11-25

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0280).

- **`CANON-028-RAW-GET-CONTRACTS`** — `fastapi-canon check composition --fail-on warning`
  now exits with code 1 when `canon.contracts.W001` finds a raw GET success
  response without documented content. Declare downloads with
  `CanonResponse.binary(...)` and intentionally bodyless successes with
  `CanonResponse.empty(status=...)` ([#227](https://github.com/mathisarends/fastapi-canon/issues/227)).

### Added

- `BinaryBody(media_type)` streams raw uploads into an async handler's
  `AsyncIterator[bytes]` parameter and declares a required binary request body
  in OpenAPI. See [raw uploads](docs/08-file-transfers.md#streaming-uploads)
  ([#226](https://github.com/mathisarends/fastapi-canon/issues/226)).
- `Telemetry(sdk=...)` lets each application own its OpenTelemetry SDK
  providers from startup to shutdown. `console(service_name=...)` prints spans
  to standard output. See [application-owned SDK](docs/10-observability.md#tracing)
  ([#225](https://github.com/mathisarends/fastapi-canon/issues/225)).

## 0.27.0 - 2026-11-24

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0270).

- **`CANON-027-PREFLIGHT-CLEANUP`** — `check composition --app module:factory`
  now closes the factory's Canon container and runs integration finalizers.
  Use a factory that returns a fresh app, or pass a module-level app by name.
- **`CANON-027-ROUTER-CONTRACTS`** — `check errors` follows statically resolved
  router includes. Rerun strict checks and declare or handle errors newly
  reported from handlers and inherited dependencies.

### Added

- `check_app(app)` and `check composition --app module:app` check the installed
  composition without entering lifespan (#223).
- Generated TypeScript WebSocket clients can await `onCredentialsExpired`
  before reconnecting (#222).

### Fixed

- Inherited router contracts no longer make unrelated operations incomplete
  when the child can be resolved. Parent router dependencies are checked for
  the operations that inherit them (#219).
- Composition preflight reports factory cleanup failures in the selected output
  format and exits with code 2.

## 0.26.0 - 2026-11-23

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0260).

- **`CANON-026-FEATURE-ERRORS`** — `Feature.errors` holds only the explicit
  `errors=` list. Read `Feature.error_registry` for the catalog merged with
  router declarations.
- **`CANON-026-SHADOWED-BINDINGS`** — A Dishka binding provided by both a
  feature and an integration, or by two integrations, can fail preflight with
  `canon.providers.E006`. Keep one binding and use `Composition.override()`
  when you need to replace it.
- **`CANON-026-TELEMETRY-BINDING`** — Configure the `Telemetry(...)`
  integration directly if you previously used `Composition.override()` to
  replace its reserved Dishka binding.

### Added

- `Integration.final_providers` lets integrations decorate effective bindings
  after overrides.
- `Integration.finalizer` runs cleanup after application shutdown closes the
  container or when the initial `build()` fails. Pass `Telemetry(shutdown=...)`
  to release application-owned SDK providers at that point (#208).
- `fastapi-canon generate --native` selects all configured Canon generators and
  skips `external` targets (#209).
- `Composition.container()` opens the composed Dishka container without a
  FastAPI application or application lifespans (#206).
- `Composition(middleware=[...])` declares ASGI middleware outermost first, with
  support for APP-scoped `Inject[T]` constructor parameters. See
  [middleware](docs/05-composition.md#middleware) (#207).

### Fixed

- `dataclasses.replace()` works on `Feature` and keeps its explicit errors (#205).
- `dataclasses.replace()` works on `Composition` and keeps its overrides, which
  `Composition(overrides=[...])` now also accepts (#211).
- Telemetry resource adapters instrument `Composition.override()` replacements
  and no longer depend on integration order (#204).

## 0.25.0 - 2026-11-23

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0250).

- **`CANON-025-DATABASE-INTEGRATION`** — `Database` is an integration. Replace
  `database.feature` in `Composition(features=[...])` with
  `Composition(integrations=[database])`, listed before `Telemetry`. The
  `Database(name=...)` parameter and `Database.feature` are removed.
- **`CANON-025-DATABASE-STARTUP-CHECK`** — The startup migration check runs
  before feature lifespans on the effective `AsyncEngine`. Run the upgrade
  before application startup, including for an engine supplied through
  `Composition.override()`. Set `check_migrations_on_startup=False` on
  `Database` when the application owns startup validation.
- **`CANON-025-MIGRATION-METADATA`** — `AlembicMigrations.metadata` can be
  `None`. Pass `metadata=` for standalone migration operations, or use an app
  target with feature `Tables` to let Canon compose it.
- **`CANON-025-SSE-MULTI-METHOD-IDS`** — A stream with `methods=["GET", "POST"]`
  publishes one operation per method. An explicit ID or custom-generated ID
  gains a `_get` or `_post` suffix. Regenerate its clients and update references
  to the shared ID.
- **`CANON-025-INTEGRATION-PROVIDERS`** — `ProviderContext.providers` includes
  providers contributed by earlier integrations. Audit integrations that
  inspect or wrap providers and order their dependencies before them.

### Added

- Feature lifespans accept `Inject[T]` parameters, resolved from the application
  container at startup. Preflight reports a service without an APP-scope binding
  as `canon.providers.E005`. See [feature lifespans](docs/05-composition.md#feature-lifespans).
- WebSocket `rejects=` and socket `closes=` accept a declared `Error`. Its status
  (401, 403, 404 or 503) names the rejection and its title is the reason. See
  [rejections](docs/integrations/websockets/03-connections-and-events.md#map-failures-to-rejections).
- `Tables(...)` lets each feature contribute its mapped classes or tables to the
  `Database`. `AlembicMigrations(metadata=...)` is optional, and
  `fastapi-canon db` accepts an application or application factory as its target.
- `Installer(before_features=True)` enters an integration lifespan before
  feature lifespans.

### Fixed

- `db revision --autogenerate` and `db check` compare the named schemas the
  metadata owns and ignore unrelated schemas.
- Composed `Tables` keep foreign keys that resolve through a `MetaData` schema.
- Feature lifespans receive `Inject[T]` services with a type-only return annotation.
- Typed problem extensions returned as model instances render with Pydantic
  serialization aliases.
- WebSocket RPC results serialize as the declared response model, including
  when a handler returns a different Pydantic model.
- Generated Python SSE clients accept parameters named `query`, `headers`,
  `content` and `adapter`.
- Validation errors for repeated query parameters report the parameter name.
- Statuses that disallow a body, such as 304, retain their status and headers
  when raised as `HTTPException`.

## 0.24.0 - 2026-11-21

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0240).

- **`CANON-024-ERROR-TITLE`** — `Error(..., title=None)` and an omitted `title`
  now derive the public title from `code` by replacing underscores with spaces
  and capitalizing the first letter. Keep explicit titles to preserve existing
  wording. Empty, whitespace-only and multiline titles remain invalid;
  `Error.title` and emitted problem titles remain strings.

- **`CANON-024-ERROR-NAMESPACE`** — Import Canon configuration errors from
  `fastapi_canon.errors` instead of `fastapi_canon.exceptions`; the old module
  is removed. Error class names and inheritance are unchanged.
- **`CANON-024-MODULE-EXPORTS`** — Ordinary modules no longer define `__all__`.
  Use named imports from documented public namespaces instead of relying on
  module export lists or wildcard imports. Package facades keep their explicit
  exports.
- **`CANON-024-PACKAGE-LAYOUT`** — Core implementations now live in
  `composition/`, `routing/`, `contracts/`, `diagnostics/` and `cli/`.
  Replace imports from the removed root implementation modules with the
  documented `fastapi_canon` facade. Import HTTP option types such as
  `RouteOptions` and `RouterOptions` from `fastapi_canon` instead of
  `fastapi_canon.api_router`. Existing root application-building imports and
  the `fastapi_canon.contracts` and `fastapi_canon.diagnostics` namespaces remain
  supported.
- **`CANON-024-CHECK-COMMAND`** — Replace
  `python -m fastapi_canon.check_error_contracts src` with
  `python -m fastapi_canon check errors src` or
  `fastapi-canon check errors src`. The old module entry point is removed;
  arguments and exit policies are unchanged.
- **`CANON-024-DURATION-UNITS`** — Use the `_seconds` suffix on
  `RpcLimits.send_timeout_seconds` and `request_timeout_seconds`, the RPC method
  declaration's `timeout_seconds`, and the timeout keywords for
  `RpcDrain.drain()`, `RpcTestClient.next_notification()` and `WebRtcRouter.aclose()`.
  Read `duration_seconds` and `accepted_duration_seconds` on WebSocket middleware
  outcomes. For external codegen targets, use `timeout-seconds` in TOML and
  `timeout_seconds` on `TargetConfig`.
- **`CANON-024-RPC-DECLARATIONS`** — Use `RpcChannelMethod` for declarations from
  `websockets.channel` and `RegisteredRpcRoute` for mounted routes from
  `websockets.routes`. Pass arguments after `messages` to `RpcSocket.create()`
  and `contract` to `bind_sockets()` by keyword.
- **`CANON-024-TRANSACTION-LOCK-CALL`** — Replace `await lock.acquire(key)` with
  `await lock(key)` on the injected `AcquireTransactionLock`.

### Added

- SSE schema and WebRTC contract commands accept synchronous zero-argument app
  factories and dotted attributes through the shared CLI loader.

## 0.23.0 - 2026-11-16

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0230).

- **`CANON-023-DATACLASS-VALUES`** — Canon dataclass values require `frozen=True`
  and `slots=True`, except records using `cached_property`. Use
  `dataclasses.fields()` or `asdict()` instead of `vars()` and `__dict__`;
  create modified values with `dataclasses.replace()`. Source-analysis reports
  expose tuples of immutable operations and diagnostics; `as_dict()` still
  returns independent JSON-compatible lists and dictionaries.
- **`CANON-023-GENERATOR-KEYWORDS`** — Construct `TargetConfig` and `Rendering`
  with named fields, for example `Rendering(files=files, write=writer)`.
  Internal `Configuration` and `StepResult` constructors are keyword-only too.
- **`CANON-023-EVENT-ATTRIBUTES`** — `SessionEvent.attributes` is a defensively
  copied, read-only mapping. Enrich attributes before constructing the event,
  or copy them with `dict(event.attributes)`. `dataclasses.asdict(event)` keeps
  its existing JSON-compatible dictionary output.
- **`CANON-023-LIFECYCLE-OBJECTS`** — WebSocket middleware scopes, `RouteContext`
  and `RpcTestError` are ordinary objects with identity, rather than dataclass
  values. Read their documented attributes and outcomes; do not use dataclass
  equality, `asdict()` or `replace()` on these live objects. Construct
  `RouteContext` with keywords, and pass `RpcTestError`'s `details` and `problem`
  by name; its string form is now the error message.

### Development

- Upgrade Smelt to 0.10.0 and enforce dataclass options and state ownership,
  duration units, explicit conditional branches and reasoned exception recovery.
  Analyzer accumulators, source caches and transport lifecycles own their state
  in ordinary classes; completed reports remain immutable snapshots.

## 0.22.0 - 2026-11-15

### Breaking changes

See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0220).

- **`CANON-022-TRANSACTION-LOCKS`** — The `TransactionLocks` alias is removed.
  Import and inject `AcquireTransactionLock` from
  `fastapi_canon.integrations.database`; `acquire(key)` is unchanged.

- **`CANON-022-BINDING-LANGUAGE`** — `BindingLanguage` is removed from
  `fastapi_canon.integrations.websockets.codegen.bindings`. Import the same
  `Literal["python", "typescript"]` type as `ClientLanguage` from
  `fastapi_canon.codegen.generators`.

- **`CANON-022-WEBSOCKET-POLICY`** — Routers using `websocket_policy=` reject
  unprotected Starlette WebSockets and later additions to native included routers.
  Declare these connections with `channel()`, `socket()` or `binary_stream()` on
  a router with the same policy or an extension. Put public WebSockets on a
  separate router without that policy.

### Added

- `WebSocketPolicy` and `APIRouter(websocket_policy=...)` share connection
  options across a router's WebSocket declarations; see
  [connection policy](docs/20-routers.md#share-websocket-connection-policy).

### Fixed

- Resolve quoted service types such as `Inject["Service"]` in FastAPI dependencies
  without exposing them as request parameters. Dependency overrides and missing
  binding checks retain the same behavior as `Inject[Service]`.
- Preserve WebSocket policy declarations through native FastAPI router wrappers
  and revalidate live included routes before inspection or dispatch.
- Forward the declared HTTP options of `WebRtcRouter`, including responses,
  redirect settings and lifecycle options. Custom lifespan state is preserved;
  sessions close before lifespan resources and router event handlers run once
  under composition.

### Development

- Upgrade Smelt to 0.8.0 and enforce its new source conventions: named tuple
  fields, at most three positional parameters, deferred annotations, shared
  `Literal` aliases and `AsyncGenerator` context managers. Public APIs are
  unchanged.

## 0.21.0 - 2026-11-14

### Breaking changes

Each `CANON-021-*` marker identifies one migration for coding agents. Apply these
changes for 0.21.0; older version sections describe their own APIs and may be
superseded here. See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0210).

- **`CANON-021-DEFAULTS`** — Optional arguments now use their default only when
  passed `None`. Empty error messages, empty path-parameter overrides and callable
  objects with false truthiness are preserved rather than replaced by inherited
  defaults. Pass `None` to request a default; replace empty endpoint names with a valid name or
  `None` to derive the name from its path.

- **`CANON-021-RPC-END`** — `RpcInputEndMessage.type` now uses the narrow enum literal
  `RpcInputMessageType.END`. Construct typed control messages with
  `RpcInputEndMessage(type=RpcInputMessageType.END)` instead of a raw Python
  string. The JSON control frame remains `{"type":"end"}`.

- **`CANON-021-OUTPUT-PATHS`** — WebSocket generation now rejects corrupt ownership
  manifests and unsafe output paths instead of ignoring them. Generated paths
  must be relative POSIX paths
  without backslashes, colons or parent traversal. Restore a corrupt
  `.rpcgen/manifest.json` from version control, or review and remove the old
  generated output before regenerating into a clean directory. Handwritten files
  are preserved; writes atomically replace each changed file. SSE and WebRTC use
  the same validated writer and retain their existing manifest formats.

- **`CANON-021-BUILD-CHECKS`** — The first `Composition.build(app)` executes feature
  checks once during preparation; repeated builds still validate the installed
  application and rerun feature
  checks. Keep checks free of side effects and remove assumptions about duplicate
  execution during the first build.

- **`CANON-021-INTEGRATIONS`** — Optional integrations use one `integrations=`
  parameter. Replace
  `Composition(mcp=McpOptions(...), telemetry=Telemetry(...))` with
  `Composition(integrations=[Mcp(...), Telemetry(...)])`, and
  `Feature(mcp=[...], instrumentation=...)` with `Feature(integrations=[...])`.
  `McpOptions` is renamed to `Mcp`.

- **`CANON-021-INSTRUMENT`** — `instrument(...)` returns one `Instrumentation`
  part; remove `*` unpacking.
  Instrumentation and `McpMount` parts fail with `canon.integrations.E001` unless
  their integration is enabled. `Telemetry` is no longer bound implicitly. Enable
  `Composition(integrations=[Telemetry.disabled()])` when keeping instrumentation
  declarations or providers that inject `Telemetry` without recording signals.
  Otherwise omit the integration.

- **`CANON-021-WEBRTC`** — WebRTC sessions use their own router. Replace
  `@router.webrtc(...)` with
  `rtc = WebRtcRouter(engine=...)`, `@rtc.session(...)` and
  `Feature(routers=[rtc])`. `CanonWebRtcRouter` is now `WebRtcRouter`, and
  `SessionOptions` is removed. Move engine, ICE-server, event-hook and origin
  options from the decorator to `WebRtcRouter`; keep per-session limits, media,
  dependencies and `raises` on `session()`. See
  [router options](https://github.com/mathisarends/fastapi-canon/blob/3901d217da91efd32e4f3c79bfaf1219d9310ea6/docs/20-routers.md#typed-sse-and-webrtc-in-the-same-feature).

- **`CANON-021-CONTRACTS`** — `ContractKind` is removed; pass strings such as
  `kinds=("openapi", "openrpc")`. Omitted `kinds` now exports every available
  kind, including custom transports. Replace `Contracts(openapi=doc)` with
  `Contracts(documents={"openapi": doc})`; `documents` is a read-only mapping.
  Replace `contracts.webrtc` with `contracts.documents.get("webrtc")` to retain
  `None` for an absent transport. `openapi` and `openrpc` accessors remain.

- **`CANON-021-CHECK-STEPS`** — MCP's `mcp.routes` and `mcp.runtime` check steps
  become `integration.Mcp`. Transport checks run under `integration.routes`;
  the detailed `rpc.method_dependencies:<feature>:<path>:<method>` and
  `webrtc.factory_dependencies:<feature>:<path>` results remain. Update tooling
  that matches aggregate step names; retain handling for those detailed results.

- **`CANON-021-GENERATORS`** — Codegen generators are loaded from
  `fastapi_canon.generators` entry points, and
  targets reject keys that their generator does not accept for the language.
  Generator extensions import `TargetConfig` from `fastapi_canon.codegen.generators`
  instead of `fastapi_canon.codegen.config`. Remove irrelevant target settings:
  for example, `package` is accepted for Python RPC, not TypeScript RPC.
  Built-in target names and version-2 configuration remain supported.

- **`CANON-021-RESOURCE-TELEMETRY`** — Enabled `Telemetry` automatically instruments
  Dishka-provided HTTPX/HTTPX2 clients and SQLAlchemy engines; instances wrapped
  with `instrument_httpx` or `instrument_sqlalchemy` are skipped. Pass
  `Telemetry(resources=[])` to opt out.
  `SqlAlchemyInstrumentation` is removed: replace
  `engine_context=SqlAlchemyInstrumentation(...)` with
  `Telemetry(resources=[SqlAlchemyEngines(pool_name=...)])` for custom options.
  Keep `engine_context=` for application-owned listeners. Explicit resource lists
  replace the defaults; include `HttpxClients()` too if both adapters are wanted.
  Manual wrappers remain supported for per-instance settings and non-Dishka resources.

- **`CANON-021-EXPECTED-ERRORS`** — Instrumented ports record declared Canon errors
  with a status below 500 as expected outcomes, even without `expected=`. They
  produce `canon.port.expected_exception`, leave span status unset and omit
  `error.type` from port spans and duration metrics. Update alerts accordingly;
  use application-owned instrumentation for a different classification.

### Fixed

- Error registry contributions survive router inclusion through a typed
  router/endpoint contract.

### Added

- `fastapi_canon.integration` for custom integrations, route contracts and
  checks; generators and CLI commands register through entry points.
- `ResourceInstrumentation`, `HttpxClients` and `SqlAlchemyEngines` for app-wide
  resource telemetry, extensible through `fastapi_canon.telemetry_resources`
  entry points.
- `AcquireTransactionLock` provides callable transaction lock acquisition.
  `TransactionLocks` remains an alias, with its existing `acquire()` operation.
- `fastapi_canon.error` exposes the read-only `ErrorCatalog` and `AnyError`
  types, `installed_catalog()`, `registry_scope()` and `resolved_registry()` for
  custom transport adapters.

### Development

- Include WebSockets implementation in root strict mypy, alongside the installed
  API-completeness check. Split concurrent RPC, stream and socket state into
  sessions, and separate feature declarations, checks and installation.
- Make shared CLI, source-analysis and telemetry interfaces explicit and reject
  private symbol imports with Ruff. Keep route provenance in a typed immutable
  record, request admission in a dedicated component, and engine callbacks and
  sender cleanup under the WebRTC runtime's ownership. `IncomingTrack.stop()`
  allows a handler to stop one incoming track before session teardown.
- Declare composition check prerequisites explicitly. Align transport lint rules
  and document reasons for type suppressions. Regenerate committed clients.
- Order callers before their helpers while preserving eager binding dependencies.
  Enforce the enabled Smelt source conventions as warnings in CI and pre-commit,
  including optional defaults, callable operations and facade ownership.

## 0.20.0 - 2026-11-13

### Added

- `export_contracts(selection=ContractSelection(...))` exports only the routes
  of installed features or exact registered paths. Selected OpenAPI documents keep
  the used tags and reachable schemas. The CLI and `fastapi-canon generate` still
  export application-wide contracts. See
  [export an installed feature](docs/22-contracts.md#export-an-installed-feature).

### Breaking changes

- Canon core requires FastAPI >=0.143.1 instead of >=0.121. FastAPI 0.138.0
  through 0.143.0 report empty paths for WebSocket routes of included routers,
  so contract export omitted their RPC endpoints; the fallback for versions before
  0.138 is removed. The `otel` extra no longer declares its own FastAPI range.
  Upgrade FastAPI to 0.143.1 or newer before upgrading Canon. Telemetry errors
  no longer name a separate core minimum.

- Source error checking preserves module identities when a package re-exports
  a same-named object, for example `from .router import router`. Previously
  hidden HTTP, SSE, WebRTC and RPC paths can now produce CAN001/CAN002 and fail
  `check errors --strict`. Before upgrading CI,
  re-scan all application import roots and review newly visible mappings and
  `raises` declarations. CAN003 still means incomplete analysis; the checker
  does not guarantee that every runtime exception is handled.

- The typed contract-export API now requires enum values for format selection.
  Pass `ContractKind.OPENAPI`, `ContractKind.OPENRPC` or `ContractKind.WEBRTC`
  from `fastapi_canon.contracts` in `export_contracts(kinds=...)`; raw Python
  strings are rejected. CLI `--kind` values and wire contracts stay unchanged.
  The new `selection=ContractSelection(...)` accepts installed `Feature` objects
  and exact registered paths. Reuse the instances passed to `Composition`;
  feature names and newly constructed equal-looking features are not references
  to the installed application. See [contract export](docs/22-contracts.md).
- Generated SSE clients derive groups and methods from the operation ID's
  namespace, matching generated RPC clients. `projects.events` is now
  `client.projects.events` instead of `client.<first tag>.projectsEvents` in
  TypeScript and `client.<first tag>.projects_events` in Python; a dotted
  namespace such as `projects.members.updates` produces nested groups. Tags no
  longer select the group of a dotted ID. IDs without a namespace keep their
  first-tag or `streams` group and method names. Regenerate SSE clients and
  update call sites from `client.<tag>.<namespaceMethod>(...)` to
  `client.<namespace>.<method>(...)`. Rename an operation or group if generation
  now reports a group/method name conflict or a reserved group. Operation IDs,
  generated type names, URLs and wire contracts are unchanged. The IR field
  `Operation.group` is now a tuple of raw group segments.

### Development

- Add reproducible pytest timing reports with fixture and subprocess counts,
  command timings and CI JUnit artifacts.
- Share compiled WebSocket TypeScript test artifacts across the session while
  retaining fresh Node processes for each scenario.
- Run static CI gates once while preserving the Python/platform runtime matrix.

## 0.19.0 - 2026-11-10

### TL;DR

- Source checking includes methods declared on simple `RpcChannel` subclasses.
  Existing `raises=` declarations and CLI flags apply.
- Customized subclasses remain visible with CAN003. Review newly discovered
  error paths before upgrading CI; runtime and client APIs are unchanged.

### Breaking changes

- Error-contract checking includes statically resolved `RpcChannel` subclasses
  that previously disappeared from reports. Empty single-base subclass chains
  use the channel and method `raises` contracts; customized subclasses remain
  visible with CAN003. Existing `--strict` or `--require-complete` checks can now
  exit 1. Before upgrading, scan all application roots, map and declare newly
  discovered errors, and review incomplete subclass declarations without
  excluding them. See the [subclass guide](docs/07-error-checking.md#rpc-channel-subclasses).

## 0.18.0 - 2026-11-10

### Added

- Executable Python/TypeScript v2 consumer examples demonstrate strict SSE
  operation selection, separate problem classes, session renewal and explicit
  connection/pool ownership. The Python example uses HTTPX2; regenerate its clients
  before running it. Live integration checks exercise both consumer languages.

### Breaking changes

- `RpcTestError` is now a mutable, unhashable dataclass exception, allowing normal
  traceback propagation through application lifespans and other context managers.
  Its constructor and public fields remain unchanged; stop relying on frozen
  instance behavior or using these exceptions as hash keys.

- `RpcTestClient` and `RpcTestStream` also accept a public application router or
  ASGI application. Configure auth, DI and connection options on the application
  and enter its lifespan explicitly; in-memory dependency overrides apply only
  to specialized routers. The expanded public signatures target Canon 0.18.0.

- The SSE IR builder accepts operation selection, and v2 SSE targets accept
  strict diagnostic policy, report paths and exact allowances. These public
  signature additions are prepared for Canon 0.18.0. Existing calls keep their
  defaults; opt in with `include-operations`, `strict`, `diagnostics` and
  `allow-diagnostics`, then review diagnostics before regenerating clients.

### Fixed

- Error-contract checking recognizes synchronous `contextlib.suppress` with
  statically resolved exception classes, including aliases and inheritance.
  Unmatched errors and dynamic suppression remain visible.

## 0.17.0 - 2026-11-10

### Breaking changes

- Remove the Python/TypeScript HTTP generator and unified domain SDK. Replace
  version-1 `[codegen]` sources/targets with the version-2 workflow in the
  [generation guide](docs/06-codegen.md). Use external OpenAPI tooling for HTTP
  and specialized SSE/RPC/WebRTC client APIs. Replace facade-specific `.safe()`, binding options
  and model identity/name mappings. Shared Python `Error` declarations and
  public problem contracts remain. JSON generation reports use schema version 2
  with per-step results. Core no longer emits SDK-only `x-canon-model-id` and
  `x-canon-model-name` hints. SDK-only `canon.codegen.*` explanation codes are
  retired. `ruff` is no longer installed by `[codegen]`.

- Error-contract source checking now follows callable instances, bound classmethod
  constructors and methods on `Self` return values. Previously hidden CAN001/CAN002
  findings can make `check errors --strict` exit 1. Before enabling the new checker
  in CI, run it against all application import roots, map escaping application
  exceptions with `Error` and declare those errors through the operation or its
  router policy. Keep `--require-complete` as the independent coverage gate; do not
  suppress dependencies or ORM calls to restore a successful exit.

### Added

- The `uploads` extra installs the multipart parser for native HTTP file and
  form inputs. A runnable example and file-transfer guide show direct
  `UploadFile`/`list[UploadFile]` declarations, scalar form fields, Dishka-owned
  storage and `CanonResponse.binary(...)` downloads. Installed-wheel smoke checks
  exercise the extra independently and alongside code generation.
- Version-2 generation exports contracts once and coordinates specialized
  clients and external HTTP generate/check commands. See the
  [design rationale](docs/06-codegen.md).

### Fixed

- Public-index release verification now exercises multipart uploads with the
  `uploads` extra, alongside code generation and in the combined installation.
- Shorten the overview and contributor guides, preserve release evidence as
  linked records, and remove obsolete shared-SDK claims from the quickstart.
- Instrumented dependencies preserve their wrapped adapter's `isinstance` identity
  during Pydantic arbitrary-type validation. Concretely typed internal service
  fields in MCP authentication tokens accept valid instrumented registries while
  retaining the proxy and its telemetry. Unrelated implementations remain invalid;
  exact `type(...)` checks and object identity still expose the proxy.
- Shared HTTP/WebSocket auth dependencies preserve caught application exceptions
  through bare re-raises. Framework HTTP/WebSocket exception aliases are recognized;
  direct `isinstance` guards on framework-injected HTTP connections exclude the
  WebSocket branch. Unresolved cross-transport narrowing remains explicit CAN003.
- Known SQLAlchemy async session/connection result wrappers retain their types
  across `await`, local assignments and aliases, including generic `Result[T]`
  annotations. Application callbacks are still followed; extracted model values
  and unknown external return types remain conservative.
- Built-in request-validation and internal-server problems use the declared
  discriminator property when joining an existing OpenAPI problem union. Unions
  discriminated by `type` now map their full problem URI instead of their `code`,
  matching runtime 422 and 500 responses. Existing `code` unions keep their
  discriminator and mapping format.

## 0.16.0 - 2026-11-07

Upgrade servers and regenerated
Python/TypeScript SDKs together. See the [upgrade guide](docs/24-upgrading.md#upgrade-to-0160).

### TL;DR

- Router contracts follow `include_router()` like dependencies: an including
  router's `raises` and `policy` extend its children, and
  `Composition(router_policy=...)` becomes
  `router_factory=lambda: APIRouter(policy=...)`.
- Declare public errors only with `raises=` across HTTP, SSE, RPC and WebRTC.
  Composition collects their `Error` instances; `error_registry=` is gone and
  `Feature(errors=[...])` lists the few errors no operation declares. SSE uses
  the same declaration for admission and terminal stream failures.
- Register reusable WebSocket admission functions with `hooks=(function, ...)`.
  `Inject[T]` obtains their results by return type or resolves application services
  through DI. The shared `APIRouter.include_channel(...)` forwards these options;
  specialized WebSocket routers remain supported.
- `APIRouter` is the only router applications use. Declare streams with
  `@router.sse(...)` and WebRTC sessions with `@router.webrtc(...)`; the SSE and
  WebRTC routers are internal. Engine, ICE, origin and limit options move to each
  declaration, and `SessionCapacity` shares a session budget across declarations.
- Generate the SDK from one application with `[codegen] app = "module:app"`;
  per-kind source tables and target `sources` lists are optional.
- Every WebSocket endpoint is declared on `APIRouter` with its path:
  `session = router.channel(path)` for JSON-RPC, `@router.binary_stream(path)`
  and `@router.socket(path)`.
- Dishka owns resources. Canon closes the admission REQUEST scope before
  acceptance. Return independently usable context data and put resources needed
  until disconnect in SESSION-scoped providers.

### Added

- `[codegen] app = "module:app"` generates the SDK from one application. It
  exports every contract kind the application has (`http`, `rpc`, `webrtc`
  sources) into `contracts = "<dir>"` (default `contracts`), detects factories,
  skips kinds without endpoints and removes their stale contract files. Targets
  without `sources` use every configured source their language supports.
  Explicit `[codegen.sources]` remain for saved inputs, mappings and selection;
  their names cannot reuse a derived source name.
- `router.channel(path, ...)` declares a JSON-RPC WebSocket and returns its
  channel. Operation names use the router's namespace; the channel is mounted when
  the router's routes are first read and frozen afterwards.
- `@router.binary_stream(path, ...)` and `@router.socket(path, ...)` declare
  binary streams and typed or raw message sockets on their own WebSocket. The
  signature sets a stream's direction and a socket's message types. Operation
  names use the router's namespace. They accept the connection options of
  `include_channel` and export the same contracts as
  `CanonWebSocketRouter.stream()`/`.socket()`.
- HTTP decorators, router construction and router inclusion expose typed
  forwarded options. `Feature.errors` reflects current router declarations,
  including operations added after the feature was constructed. Composition
  collects these errors at build time for HTTP, SSE and RPC alike.
- Common Python SDK constructors type the injected HTTP client, source bindings
  and borrowed RPC clients. Per-source connection option types are derived from
  the actual binding signature, including retry, reconnect and authentication
  callbacks. Closing the SDK cancels owned pending binding initialization, so a
  timed-out eager WebSocket handshake cannot stall context-manager exit.

- Common Python SDKs are formatted with Ruff, including cleaned and sorted
  imports. The codegen extra now supplies Ruff. Common TypeScript SDKs support
  `verbatimModuleSyntax`, `exactOptionalPropertyTypes`, `noUnusedLocals` and
  `noUnusedParameters` together with strict Node ESM compilation.
- Common SDK collection signatures retain their complete canonical types,
  including typed maps and string enums nested inside arrays. Public namespace
  spelling is normalized before grouping, so `projects.get` and `Projects.list`
  share one group without losing either method.

- Generated common SDKs expose one public typed error class per canonical
  problem across HTTP, SSE and RPC, plus a public `HttpError`. TypeScript calls
  provide `.safe()` with separate declared and unknown-problem results;
  transport/protocol failures and cancellation still throw. `await using`
  closes TypeScript clients, operation descriptions/deprecation/errors appear
  in JSDoc, signatures use direct model/scalar types, and root model exports
  exclude protocol envelopes. Public error payloads are unchanged; HTTP body
  and response diagnostics stay out of exception messages and TypeScript JSON
  serialization. TypeScript RPC output uses Node-ESM-compatible `.js` imports.

- `Error` infers `extensions_model` from an `extensions` renderer annotated to
  return a Pydantic model, such as `def fields(error) -> RetryFields`. Callable
  extensions without such an annotation still require `extensions_model=`, and
  an explicit `extensions_model=` keeps precedence.
- `APIRouter.sse()`, `include_channel()` and `webrtc()` declare their forwarded
  options as typed keyword arguments (`StreamOptions`, `ChannelOptions` and
  `SessionOptions` in `fastapi_canon.api_router`). Editors complete them and type
  checkers reject misspelled options at the call site instead of at import time.
  Runtime behavior is unchanged.
- `Inject[T]` resolves application services in ordinary FastAPI dependency
  functions, not only in endpoint parameters. Authentication and precondition
  dependencies no longer need Dishka's `@inject` with `FromDishka[T]`;
  `app.dependency_overrides` keeps addressing the original function, and
  composition preflight reports missing bindings of nested dependencies
  (`canon.providers.E003`) before installation.

- Documentation records the DX decisions on MCP activation, the shared router
  prefix, feature metadata ownership, WebSocket `context=` terminology and the
  preferred generation command, and explains MCP error masking with `ToolError`.
  No runtime behavior or public API changed.
- Source checking resolves bounded direct local router/channel factories without
  executing them. HTTP/SSE/RPC endpoints, static error contracts and helper calls
  use independent lexical scopes and stable factory-qualified names. Dynamic
  captures/setup and unsupported factories remain incomplete.

- Source checking follows supported local sync/async context-manager enter,
  body and exit calls. Literal exit suppression and multiple-manager order are
  modeled; unknown suppression, external/decorated/inherited protocols and
  unsupported bindings retain CAN003 without importing application code.

- Source error checking follows explicit calls in eager list/set/dict
  comprehensions, including iterable/filter/result paths, nested clauses and
  supported async forms. Comprehension bindings stay local. Generator expression
  creation no longer counts its deferred body/filter errors as executed; direct
  iteration follows the body, while unproven consumers retain CAN003.

- `fastapi-canon explain CODE` explains existing source, composition and common
  generation codes with a meaning, example, repair and guide. Text is the default;
  `--format json` returns a versioned object. Unknown/application-defined codes
  exit 2 with a hint. Lookup is offline and imports no application or optional
  runtime; checker ownership and emitted code names remain unchanged.

- Common SDK generation supports `--format json` with a versioned envelope for
  success, drift, source-located validation warnings and preflight errors.
  Operation/source/target metadata is reported where available; `--diff` stays
  read-only and puts its diff in a separate JSON field. App stdout cannot mix
  into JSON reports. The Python `(changed, report)` return and specialized
  generators retain their contracts.

- Application CLI targets share dotted-reference and synchronous zero-argument
  factory loading. `inspect` and `check composition --app` accept app factories
  automatically; `inspect --factory` remains accepted. App instances are never
  called as ASGI functions, and common SDK generation reuses each configured
  factory result across contract formats without entering lifespan.

- WebRTC session factories resolve `Inject[T]` and `FromDishka[T]` automatically
  from the WebSocket SESSION container, including sync/coroutine functions and
  sync/async generator dependencies. FastAPI path/header inputs and pre-accept
  HTTP denials are preserved. Generator teardown runs after session cleanup and
  before SESSION provider cleanup; no HTTP Request is inserted into signaling.

- The default `APIRouter` injection supports typed async/sync callable instances,
  bound methods and `functools.partial`, including module/class future
  annotations and inherited call methods. `Inject`/`FromDishka` parameters stay
  out of public schemas, request cleanup and operation names are preserved, and
  caller-owned objects/functions/partial keywords are not modified.

- `APIRouter`, `CanonRouter` and `CanonStreamRouter` accept `namespace=` for
  automatic `<namespace>.<function_name>` HTTP/SSE operation IDs. Without a
  namespace, omitted IDs use the function name. Explicit IDs and custom FastAPI
  ID generators take precedence. Composition and `fastapi-canon check composition`
  reject collisions with `canon.routing.E002`; SDK generation also rejects
  duplicate IDs before writing output, without adding disambiguating suffixes.
  The bundled `build-canon-backend` skill demonstrates namespace-based HTTP/SSE
  names, stable explicit overrides and CLI collision diagnostics.

- `fastapi-canon check errors` also checks `APIRouter.sse()` streams,
  `APIRouter.webrtc()` sessions and `RpcChannel` methods against their `raises=`
  declarations. Loops are now analyzed, and iterating a generator follows
  its body. JSON reports include each operation's `transport`.

- `fastapi-canon check errors` treats calls into packages outside the scanned
  roots (standard library, Pydantic, SQLAlchemy, FastAPI security objects) as
  library calls that raise no application exceptions, instead of reporting
  `CAN003`. Application callables passed to them and construction hooks of
  library-based classes such as `model_post_init` are still followed; decorated
  hooks such as Pydantic validators keep the operation incomplete.

- `fastapi-canon check errors` resolves abstract Dishka ports statically. Calls on
  an abstract method or `Protocol` member follow the implementations bound by
  `Provider` classes in the scanned roots (`@provide` factories and
  `provide(Impl, provides=Port)`); several bindings contribute the union of their
  errors. Abstract calls on `self` follow concrete subclasses, and generic or
  `ABC` base classes no longer hide inherited methods. Unbound ports still
  produce `CAN003`, now reported as
  `abstract implementation without Dishka binding: <method>`.

- `Composition.override(*providers)` returns a copy whose Dishka providers
  replace existing feature bindings, for example fakes in tests. Overrides that
  provide a type no feature provides fail with `canon.providers.E001`.

- `fastapi_canon.APIRouter` resolves `Inject[T]` and Dishka's `FromDishka[T]`
  parameters of HTTP and SSE endpoints without `route_class=DishkaRoute` or
  `@inject`. Injected parameters stay out of the OpenAPI contract, synchronous
  handlers are supported, and endpoints already decorated with `@inject` or
  routers with an explicit `route_class` keep their behavior. FastAPI dependency
  functions that use `FromDishka[T]` still need `@inject`.

- `McpOptions(auth_factory=..., middleware_factory=...)` builds app-specific
  FastMCP adapters from the borrowed Dishka APP container. Synchronous factories
  are validated during composition preflight before application mutation.

- Public `fastapi_canon.integrations.mcp.McpScope` opens an independent Dishka
  REQUEST scope for native MCP injection and returns its container. Applications
  can retain operation-owned resources through shielded execution without
  importing Canon's implementation helpers.

- `McpOptions` accepts `stateless_http`, `mask_error_details` and root
  `middleware`. Both boolean options default to `None`, preserving native
  FastMCP settings. Middleware wraps mounted feature execution inside Canon's
  dependency scope.

- Root `Inject[T]` is shared by WebSocket and MCP integrations. WebSocket
  context functions support `Inject[T]` and reusable `hooks=(function, ...)`
  registrations keyed by return type. Hooks can combine injected services with
  FastAPI path, header and dependency parameters; their results are available
  to connection handlers without becoming public protocol parameters.
- `fastapi_canon.Scoped[UseCase]` executes an async callable use case in a fresh
  short service scope per invocation. Its call preserves argument and result
  types and finishes provider cleanup before returning. Register wrappers at
  APP scope; retain `ServiceScope` for multiple calls sharing one transaction.
  This API is opt-in and introduces no additional breaking changes: existing
  `ServiceScope` signatures, provider lifetimes, transport injection markers,
  routing defaults and dependency requirements are unchanged. Existing
  applications require no migration to continue using their current APIs.
  See [short use-case calls](docs/09-database.md#short-scopes-for-workers-and-streams).

- The bundled `build-canon-backend` skill explains Canon's components and
  Composition/Dishka wiring through focused references and small examples.
  `fastapi-canon skill install --force` refreshes complete skill trees from the
  installed library, restoring missing resources and removing obsolete ones.
  Upgrade the project's Canon dependency first to obtain a newer bundle.

- A shared root `APIRouter` with typed `sse(...)`, reusable
  `include_channel(..., path=...)` and managed `webrtc(...)` declarations.
  `RpcChannel()` supports anonymous groups and snapshot-based
  `include_channel(..., namespace=...)` composition. Existing specialized routers,
  wire controls and generated-client runtimes remain supported. See
  [the shared router guide](docs/20-routers.md).

- Public `fastapi_canon.export_contracts(app)` and `Contracts` snapshot API for
  HTTP/SSE OpenAPI, mounted RPC OpenRPC and WebRTC session contracts. RPC paths
  come from the registered routes, including nested router and mount prefixes;
  custom handlers keep their declarations. Unmounted operations are omitted and
  ambiguous endpoints, operation names and protocol versions fail explicitly.
- `fastapi-canon contracts export --app module:create_app --output-dir
  contracts`, automatically accepting an existing app or invoking a synchronous
  zero-argument app factory, with format selection, public RPC origin,
  deterministic JSON and read-only `--check`/`--diff`. It needs no SDK target
  configuration and never
  enters application lifespan or resolves runtime dependencies. See
  [application contracts](docs/22-contracts.md) for factories without placeholder
  secrets and the distinction between runtime and contract-affecting settings.
- Common SDK generation accepts the same FastAPI app/factory as an OpenRPC source
  and reuses one factory result across all source formats and targets. Bindings
  from these new app contracts inherit the SDK's public base URL. Offline
  generation continues to consume saved contracts without importing application code.
- `Composition.check(app)` provides structured preflight findings and per-check
  execution status without starting resources. `Feature(checks=...)` adds explicit
  synchronous checks over immutable composition descriptions.
- `fastapi_canon.inspect_app(app)` explains installed HTTP operations, feature ownership,
  effective prefixes, provider-source names and dependency/error provenance.
  Look up operations by endpoint symbol with `operation(endpoint)` or by public
  ID with the explicit `operation_by_id(...)` method. It reads the snapshot that
  `build` recorded on the application, so the composition is not passed again.
- `fastapi-canon check composition` and `fastapi-canon inspect` expose the same
  Python APIs in text or versioned JSON, separately from import-free source checks.

### Fixed

- Closing a common TypeScript SDK cancels owned pending RPC binding initialization,
  including stalled eager WebSocket handshakes. Individual call cancellation and
  timeouts still leave shared initialization available to other calls. Regenerate
  TypeScript SDKs to receive the fix; RPC `connect()` also accepts an optional
  signal for eager connection establishment.

- SSE terminal problems and exported stream contracts include errors inherited
  from enclosing routers and router policies, including composition's application
  router. Reused child routers keep each inclusion's error contract independent.

- Concurrent Python SDK calls preserve the RPC connection error when shared
  binding initialization fails, and subsequent calls can retry. Regenerate
  Python SDKs to receive the runtime fix.

- HTTP injection and Canon SSE reuse `Annotated[Request, ...]` parameters instead
  of adding a second request parameter that causes missing-argument failures.

- CLI help explains target/factory syntax, default and repeatable target
  selection, JSON/text modes, import/lifespan behavior and command-specific
  exit policies. Source read errors identify the invoked public command.
  Parsing, supported forms, defaults and exit conditions are unchanged.

- `inspect_app(app).operation(events)` retains the declared SSE callable
  through terminal processing and automatic injection wrappers, including sync
  generators and nested prefixes. Explicit user decorators retain their own
  registered identity, and ambiguous registrations still require ID lookup.
  References remain outside exported OpenAPI and JSON snapshots.

- HTTP path collision checks retain converter matching when native telemetry
  wrappers in FastAPI 0.143.0 omit their cached route regex. Repeated composition
  builds and late collision checks reconstruct the regex from the effective
  declared path instead of failing with an AttributeError.

- Telemetry configuration errors name the current core minimum, FastAPI 0.121,
  instead of 0.115.

- Generated Python SSE clients annotate their event adapters explicitly. With
  Pydantic 2.11 through 2.13, strict Pyright inferred `TypeAdapter[Unknown]` for
  annotated event unions; generated runtime behavior is unchanged.

### Development

- CI runs the full Python suite against the lowest direct dependencies the
  declared ranges allow, on Python 3.12, alongside the installed-wheel minimum
  matrix. Development tool floors are raised to versions that pass the suite:
  pytest 9.1, pytest-asyncio 1.4, Ruff 0.15 and Uvicorn 0.53.
- Pull requests run the static gates once and the suite on Python 3.12 and 3.14.
  Documentation-only changes skip the suite; dependency, browser and artifact
  checks run when their inputs change. Pushes to `main`, manual runs and the
  `full-ci` label run the complete matrix. The weekly upstream canary adds
  Python 3.13.
- The reference service names its operations through router `namespace=`
  (`tasks.create`, `tasks.list_recent`, `tasks.complete`, `system.health`)
  instead of flat explicit operation IDs, so its generated SDK groups task
  methods under `client.tasks`. The router guide imports `RpcChannel` from
  `fastapi_canon.integrations.websockets`, where it is defined.

### Breaking changes

- Generated TypeScript RPC `connect()` options now include an optional `signal`
  for eager initialization. Regenerate common and RPC SDK outputs together so
  the facade can cancel pending handshakes; connection-option wrappers must
  preserve the signal. Rename an OpenRPC server URL variable named `signal` to
  avoid the new option's reserved name. Existing calls without a signal remain valid.

- RPC now preserves plain Pydantic models' declared aliases, validation settings
  and extra-field policy instead of cloning them with camel-case aliases and
  `extra="forbid"`. Regenerate clients for the declared wire shape. Inherit from
  `RpcModel` or explicitly configure aliases and `extra="forbid"` before upgrading
  to retain the previous RPC convention. Shared HTTP/SSE/RPC DTOs need one semantic
  model identity and compatible schemas, without an adapter-specific workaround.
- Problem `title` remains required public text but is no longer a literal in
  generated Python/TypeScript models, including built-in problems. Regenerate
  and distribute clients before changing server titles, and replace title-based
  discrimination with error classes or problem `type`. `Error(title=...)` and
  the default server payload stay supported; no private diagnostics are added.

- Regenerate common Python SDKs and type wrapper dictionaries with the generated
  `Bindings`, `Clients` and per-source connection option types. Misspelled
  options, wrong HTTP client objects and unknown source names now fail static
  checks. Router wrapper dictionaries should use the matching option types from
  `fastapi_canon.api_router`; forwarded HTTP keywords no longer accept `Any`.

- Regenerate common SDKs. TypeScript `RequestOptions` becomes protocol-specific
  `CallOptions`, `HttpOptions` and `StreamOptions`; replace SSE `timeoutMs` with
  `openTimeoutMs` and/or `idleTimeoutMs`. RPC `timeoutMs` now enforces the total
  deadline. Python's omitted timeout now inherits the injected HTTP client;
  pass `RequestOptions(timeout=None)` to disable it explicitly. HTTP, SSE and
  RPC now throw the same public canonical error subclass. Replace imports of
  binding-private error classes with SDK-root imports.
  Parameterless TypeScript methods now take options as their first argument;
  remove the former empty parameter object. HTTP/RPC/SSE deadlines consistently
  raise native `TimeoutError` DOMExceptions, distinct from caller cancellation.
- OpenAPI tags no longer determine common SDK names. Use router `namespace=`,
  dotted `operation_id`, `x-canon-operation`, or source `operations` mappings to
  preserve existing groups; unqualified IDs now produce root methods. The
  canonical-errors example uses `projects.get` and `projects.events` wire IDs.
  TypeScript root exports now contain reachable domain/problem models; remove
  consumer dependencies on protocol envelopes and implementation aliases.

- `Composition(router_policy=...)` is removed. A Canon router's `raises`,
  `http_statuses` and `policy` now extend every HTTP operation it includes with
  `include_router()`, like its `dependencies`, so the application router carries
  composition-wide contracts. Migrate
  `Composition(router_policy=P, router_factory=lambda: APIRouter(prefix="/api"))`
  to `Composition(router_factory=lambda: APIRouter(prefix="/api", policy=P))`;
  without a factory use `router_factory=lambda: APIRouter(policy=P)`.
- Parent router `raises=`, `http_statuses=` and `policy=` are no longer local to
  the parent's own operations. Included child operations now document those
  errors in OpenAPI, the composition snapshot and generated clients. Move
  declarations that should stay local onto the parent's routes or a sibling
  router. A child's manual `responses=` entry for an inherited status is
  rejected like a local collision.
- Composition snapshots report errors and dependencies contributed by the
  application router with origin `composition.router_factory`; the
  `composition.router_policy` origin no longer exists. The error-contract checker
  marks operations incomplete (CAN003) when routers are included into a Canon
  router that declares `raises`, `http_statuses` or `policy`.
- `error_registry=` is removed from `APIRouter`, `CanonRouter`,
  `CanonStreamRouter`, `CanonWebRtcRouter`, `RouterPolicy` and `RpcChannel`, and
  `RouterPolicy.error_registry` no longer exists. `raises=` is the only
  declaration on routers, policies, channels and operations. Delete
  `error_registry=...` arguments whose errors are already declared in `raises=`;
  move errors that no operation declares into `Feature(errors=[...])`.
- `Feature(errors=...)` takes a sequence of `Error` instances instead of an
  `ErrorRegistry`, and `Feature.errors` is a tuple of `Error` (empty instead of
  `None`). Migrate `Feature(errors=ErrorRegistry(errors=[a, b]))` to
  `Feature(errors=[a, b])`, `feature.errors.errors` to `feature.errors` and
  `feature.errors.contains(a)` to `a in feature.errors`.
- A problem-type URI prefix can no longer be attached to a router, policy or
  channel through `ErrorRegistry(type_base=...)`. Set it once with
  `Composition(errors=ErrorOptions(type_base=...))`; an explicit `Error.type`
  keeps its own URI. Applications assembled without `Composition` install
  `ErrorRegistry(errors=[...], type_base=...).install(app)`, which stays public in
  `fastapi_canon.error` for that purpose. Standalone SSE streams and RPC channels
  resolve URIs through the installed catalog.
- The error-contract checker's catalog is now every `Error` referenced in a
  `raises=` or `errors=` keyword in the scanned source. A mapping listed only in
  `Feature(errors=[...])` reports `CAN001` for operations that raise it without
  declaring it. `ErrorRegistry(...)` declarations no longer contribute mappings,
  and the `CAN002` message names the application catalog instead of the router
  registry.
- Static `Error(headers={...})` values are now documented in OpenAPI as
  constant string headers without `openapi_headers=`, and `Error.openapi_headers`
  reports these effective definitions. An `openapi_headers=` entry still replaces
  the generated definition for the same header name, compared case-insensitively.
  Two errors with the same status and different static values for one header now
  fail OpenAPI generation as conflicting headers; give them distinct statuses or
  one shared `openapi_headers=` definition. Remove `openapi_headers=` entries that
  only repeated `{"schema": {"type": "string"}}` for a static header.
- `ExceptionHandlerSpec` is removed from `fastapi_canon`. `Feature` takes
  `exception_handlers=` as a mapping from exception class to handler, like
  FastAPI's `exception_handlers=`, and `Feature.exception_handlers` is a
  read-only mapping. Migrate
  `exception_handlers=[ExceptionHandlerSpec(DomainError, handler)]` to
  `exception_handlers={DomainError: handler}`, and iterate
  `feature.exception_handlers.items()` instead of reading `spec.exception` and
  `spec.handler`.
- Supported nested route factories now report contract gaps instead of blanket
  CAN003, and their operation names become `module.factory.<locals>.endpoint`.
  Before adopting 0.16.0, update report-name filters and map/declare newly exposed
  escaping errors. Path and decorator line remain separate report fields; see
  [factory coverage](docs/07-error-checking.md#direct-local-route-factories).
- `StreamRouter`, `CanonStreamRouter`, `WebRtcRouter` and `CanonWebRtcRouter`
  are no longer exported from `fastapi_canon.integrations.sse` or
  `fastapi_canon.integrations.webrtc`. Declare streams on an `APIRouter`: migrate
  `streams = CanonStreamRouter(prefix="/runs")` with `@streams.stream(path, ...)`
  to `router = APIRouter(prefix="/runs")` with `@router.sse(path, ...)`, and
  `app.include_router(streams)` to including `router` in a `Feature`. A typed SSE
  stream ends with `canon.complete` and reports failures as `canon.problem`, so
  regenerate SSE clients after the migration. Existing plain SSE endpoints can
  still get generated clients from an OpenAPI 3.2 contract
  ([native transports](docs/integrations/sse/03-native-transports.md)).
- WebRTC sessions are declared with `@router.webrtc(path, ...)` instead of
  `rtc = WebRtcRouter(engine=..., prefix=...)` with `@rtc.session(path, ...)`.
  Router-level `engine=`, `ice_servers=`, `on_event=`, `allowed_origins=` and
  `limits=` move to each `webrtc()` declaration; put the path prefix on the
  `APIRouter`. Shared declaration settings can be module constants, as in
  `examples/webrtc/practice`.
- A router-wide `max_sessions=` and `WebRtcRouter.active_sessions` are replaced by
  `SessionCapacity`. Migrate `WebRtcRouter(max_sessions=50)` to
  `CAPACITY = SessionCapacity(max_sessions=50)` passed as `capacity=CAPACITY` to
  every declaration that shares the budget, and read `CAPACITY.active`. A
  declaration's own `max_sessions=` keeps limiting that declaration.
- `fastapi_canon.integrations.webrtc` no longer re-exports the engine adapter
  types, `AdmissionErrors` or `SessionDeclaration`. Import `Engine`,
  `EngineCapabilities`, `PeerConfig`, `PeerObserver`, `SessionDescription` and the
  other adapter types from `fastapi_canon.integrations.webrtc.engines`. The SSE
  and WebRTC facades no longer export `__version__`; use
  `fastapi_canon.__version__`.
- The `agent_runs` SSE example contract now uses Canon terminal frames and
  problem details. Its regenerated clients raise `ProblemError` for problem
  responses instead of `HttpError`, and consumers decode validation problems from
  `ProblemError.problem`.

- Supported context-manager paths can now expose CAN001/CAN002 gaps previously
  hidden behind unsupported `with`/`async with` statements. Before enabling strict
  checking on 0.16.0, map these escaping errors and declare them in `raises`.
  Keep CAN003 for managers whose suppression/protocol remains unknown; see
  [context-manager coverage](docs/07-error-checking.md#analysis-boundaries).

- Source checking can now report CAN001/CAN002 for newly followed comprehension
  paths that previously retained incomplete analysis. Before adopting 0.16.0,
  review new findings and declare their existing Error mappings in `raises`, or
  add missing mappings, before enforcing strict CI. Unresolved protocols and
  consumers still retain CAN003; do not treat those reports as full coverage.
  See [comprehension coverage](docs/07-error-checking.md#analysis-boundaries).

- Unexpected common-generation failures now omit raw exception contents in
  text/JSON diagnostics. Before adopting 0.16.0, update parsers that depended on
  arbitrary stderr text to use the documented JSON `schema_version`, code and
  location fields. Known validation messages remain readable; source warnings
  report constraint locations without copying schema values. See
  [0.16.0 generation diagnostics](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.16.0/docs/unified-canon-concept.md#json-generation-diagnostics).

- CLI target loading rejects async/generator factories, awaitable/generator
  results and uninspectable or required-argument factory signatures consistently.
  Before adopting 0.16.0, use a synchronous inspectable zero-argument wrapper
  returning an app or materialized contract value. Import/factory errors now
  expose the target, phase/type and hint instead of arbitrary exception contents;
  update output parsers that depended on raw error text. Keep eager runtime
  configuration in lifespan/dependency code. Common SDK `factory = true`
  selection and standalone contract forms remain available. See
  [target loading rules](docs/22-contracts.md#application-target-rules).

- Composition rejects WebRTC factory marker roots unavailable through APP/SESSION
  scope with `canon.providers.E004`. Before adopting 0.16.0, register missing
  services/components at APP or SESSION scope and move per-message REQUEST work
  into explicit child scopes. External containers and unsupported explicit
  wrappers keep ownership with skipped coverage; nested FastAPI dependencies
  remain outside this check. See [factory preflight](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.36.0/docs/23-checks-and-diagnostics.md#webrtc-factory-dependency-preflight).

- Non-function endpoint callables now need inspectable, named parameter
  signatures. Opaque, variadic and remaining positional-only forms fail during
  setup with a targeted TypeError. Before adopting 0.16.0, wrap them in a typed
  named-parameter function, or bind positional-only arguments with a partial.
  Endpoint constructors needing injection require a function or callable
  instance. Injection markers in an effective custom signature are now honored;
  register their providers, or remove the marker when the parameter is public
  request data. See [typed callable endpoints](docs/20-routers.md#typed-callable-endpoints).

- Composition preflight validates HTTP/SSE endpoint `Inject[T]` and
  `FromDishka[T]` roots with `canon.providers.E003`. Before adopting 0.16.0,
  register missing service/component bindings at a scope available to the
  endpoint. HTTP handlers can use APP/SESSION/REQUEST services. Typed SSE bodies
  execute after HTTP REQUEST cleanup, so inject APP services or APP-scoped
  `ServiceScope` factories for short request-scoped work inside the stream.
  Stream bodies that previously failed at iteration, or borrowed closed REQUEST
  resources, are rejected before installation. Custom route classes and external
  containers keep ownership with skipped preflight coverage; review incomplete
  reports before using `--require-complete`. FastAPI dependency functions remain
  outside this endpoint-root check. See [endpoint dependency coverage](docs/23-checks-and-diagnostics.md#http-and-sse-endpoint-dependency-preflight).

- Composition preflight validates default-resolver JSON-RPC method `Inject[T]`
  roots and rejects missing default-component APP/SESSION/REQUEST bindings with
  `canon.providers.E002`. Before adopting 0.16.0, register each service in feature
  providers at a scope available to the call. Framework connection/path values
  and reachable context-hook results do not require duplicate providers.
  Custom resolvers, resolver scopes, dynamic admission values, external
  containers and unsupported transport roots remain application-owned; their
  skipped checks make preflight reports incomplete rather than failing against
  an unrelated Dishka graph. Assess that coverage before using
  `--require-complete`. Provider bodies and lifespans are never executed by this
  validation. See [RPC dependency coverage](docs/23-checks-and-diagnostics.md#rpc-method-dependency-preflight).

- Composition preflight rejects duplicate effective WebSocket paths across
  features and existing application routes with `canon.routing.E004`, including
  native WebSockets colliding with JSON-RPC channels and equivalent parameter
  names/converters. Before adopting 0.16.0, give each contribution a distinct
  effective path or remove the duplicate. Changing the endpoint name or channel
  namespace does not change dispatch. HTTP and WebSocket routes can still share
  a URL. See [path validation](docs/23-checks-and-diagnostics.md#findings-and-coverage).

- Composition now rejects ambiguous HTTP method/path contributions with
  `canon.routing.E003`, including hidden routes, existing application routes and
  paths differing only in parameter names with equivalent converter regexes.
  Before adopting 0.16.0, remove duplicate registrations or give them distinct
  effective paths or HTTP methods. Different operation IDs do not prevent route
  shadowing. Intentional static/parameter overlap remains supported; see
  [HTTP path checks](docs/23-checks-and-diagnostics.md#findings-and-coverage).

- Provider-factory analysis in `fastapi-canon check errors` now follows local
  reassignments, aliases and conditional return/yield paths in execution order.
  Strict checks can fail for previously missed implementation errors; unmodeled
  factory control flow remains incomplete (`CAN003`). Before adopting 0.16.0,
  declare the actual implementation errors in `raises=` (and map them to `Error`
  values), or simplify opaque factories to explicit supported bindings. Do not
  rely on an earlier assignment or an unreachable return to establish coverage.

- Automatic HTTP/SSE operation IDs now use the endpoint function name, optionally
  prefixed by the declaring router's `namespace`, instead of FastAPI's default
  function/path/method combination. This changes exported OpenAPI and generated
  SDK members and belongs to 0.16.0. Preserve existing public names by copying
  their previous OpenAPI `operationId` into explicit `operation_id=` declarations,
  or keep the legacy naming policy with
  `generate_unique_id_function=fastapi.utils.generate_unique_id` on the router.
  When adopting the new names, update operation mappings and regenerate SDKs.
  Rename colliding functions, use distinct namespaces, or set distinct explicit
  IDs; reused handlers and multiple-method routes no longer receive automatic
  path/method suffixes. Declare separately named operations for separate mounts
  or HTTP methods. See [operation naming](docs/20-routers.md#automatic-http-and-sse-operation-names).

- `Composition.build(app)` replaces `Composition.apply(app)` and
  `Composition.validate(app)`. It installs the composition, checks the installed
  application including OpenAPI and returns it, so an application can no longer
  start unvalidated. Replace `composition.apply(app)` and any following
  `composition.validate(app)` with `composition.build(app)`; register plain
  FastAPI routes before calling `build`, or call `build` again after adding them.
  `Composition.check(app)` remains the non-raising report. This change belongs to
  the next minor release, 0.16.0.

- SSE removes `stream_raises=` from `CanonStreamRouter` and its stream decorators,
  including `APIRouter.sse()`. Merge previous `raises` and `stream_raises` values
  into one `raises=[...]` declaration. Router-level and operation-level errors now
  describe both HTTP admission responses and terminal `canon.problem` frames;
  the failure phase determines the transport representation. Keep admission
  checks in dependencies because generator bodies execute after response start.
  Regenerate SDKs to include the combined admission and stream problem contracts.
  This change belongs to the next minor release, 0.16.0.
- `raises=` automatically registers canonical `Error` definitions on routers,
  policies, SSE streams, WebRTC admission and RPC channels/operations. Remove
  duplicate registry entries and `error_registry=` arguments used only to repeat
  these declarations. List additional undeclared errors with
  `Feature(errors=[...])`, and configure a common problem URI prefix with
  `Composition(errors=ErrorOptions(type_base=...))`.
  Repeated references to the same definition are deduplicated;
  conflicting definitions still fail configuration checks.
- The new MCP factory fields extend `McpOptions` for 0.16.0. Move auth and shared
  middleware adapters that read `app.state.dishka_container` into synchronous
  factories receiving the container directly. Supply either `auth` or
  `auth_factory`; factories must not resolve resources or start tasks during
  composition preflight.

- The MCP facade adds the public `McpScope` API for 0.16.0. Replace custom imports
  of `integrations.mcp.dependencies.request_scope` and `inject_handler` used to
  obtain a scoped container with `async with McpScope(app_container)() as scoped`.
  Normal composed MCP calls retain their existing scope behavior.

- The new MCP option fields extend the public `McpOptions` constructor for
  0.16.0. Existing declarations retain their behavior. To preserve a previous
  custom stateless endpoint when adopting Canon, set
  `McpOptions(stateless_http=True)` explicitly.

- MCP discovery and execution reject duplicate public component identities across
  mounted servers, including collisions produced by namespace concatenation.
  Rename local tools/prompts or their mount namespaces before upgrading to
  0.16.0. Distinct FastMCP versions remain supported. Validation uses the live,
  caller-visible catalog and does not query authenticated providers at startup.

- MCP installation rejects existing application and feature HTTP routes or mounts
  that shadow its endpoint, including router prefixes and catch-all paths. Move
  those routes or select a distinct `McpOptions(path=...)` before upgrading to
  0.16.0. Preflight reports `canon.mcp.E001` before application mutation.

- WebSocket context preparation with `resolver=Dishka()` now owns a short
  REQUEST scope and closes it before acceptance. Return independently usable
  context data; put connection-lifetime resources in SESSION-scoped providers.
  Context `FromDishka[T]` parameters also resolve in this short scope, so code
  retaining admission resources through an accepted connection must migrate.
  Existing `FromDishka[T]` syntax remains supported. Move resource ownership to
  the appropriate Dishka provider and pass immutable IDs or other independent
  values through the context. Generator resources belong in Dishka providers,
  not in `hooks=`. RPC wire formats and generated clients are unchanged.
- `fastapi-canon skill install` now creates both
  `.agents/skills/build-canon-backend` and `.claude/skills/build-canon-backend`.
  Use `--destination .agents/skills/build-canon-backend` to retain the previous
  single-directory behavior. Existing destinations still require explicit
  `--force` to overwrite; keep local customizations outside the managed skill.

- Duplicate HTTP operation IDs now fail composition installation. Assign distinct
  `operation_id` values, including across existing app routes and features.
  Split multi-method routes when they would export the same operation ID twice.
- Composition preflight now compiles HTTP/OpenAPI contracts before installation.
  Fix invalid response/catalog metadata before `apply()`; failures previously
  deferred to OpenAPI generation can now occur during application construction.
- `Composition.validate(app)` also runs registered feature checks. Keep checks
  deterministic and free of startup work; migrate configuration diagnostics to
  the structured `check(app)` report. Configuration failures remain subclasses of
  `FeatureConfigurationError` and include finding codes and remediation hints.

- Composed applications now install the configured validation, HTTP-exception
  and unhandled-error normalizers even without a domain registry. The fallback
  problem type base is `urn:fastapi-canon:problem`. To retain application-owned
  framework handlers, disable the corresponding normalizers through `ErrorOptions`;
  an already installed registry must use the same options as the composition.
- Install compositions and error registries before application startup. OpenAPI
  is validated before application resources open, and operation IDs must be unique.
  Explicit feature registries supplement automatically collected router registries.
- Normalized validation and internal failures participate in the documented
  422/500 problem unions. Regenerate SDKs when adopting these response contracts.
  These changes require the next minor release when this unreleased work ships.
- Error installation rejects domain exception classes and codes reserved by the
  enabled normalizers (`request_validation_error` and `internal_server_error`).
  Rename domain codes, use application-specific exception classes, or disable the
  relevant normalizer. Normalization flags must be booleans, and `ErrorOptions`
  now validates registry names and absolute, query-free, fragment-free type bases
  at construction instead of accepting invalid values until installation.
- The core now requires `dishka>=1.10,<1.11`, and the `aiortc` extra requires
  `aiortc>=1.14,<1.16`. Composition reads Dishka's container registry and
  injection helpers, and the aiortc engine preserves negotiated codecs through
  transceiver internals; neither upstream guarantees them across minor releases.
  Before adopting 0.16.0, keep Dishka on 1.10.x and aiortc on 1.14.x or 1.15.x.
  Later Canon releases widen these ranges after the upstream canary passes. See
  [upstream internals](docs/25-compatibility.md#upstream-internals).

- The `fastapi_canon` root exports only the names needed to build an
  application: `APIRouter`, `CanonResponse`, `Composition`, `Error`,
  `ErrorOptions`, `ExceptionHandlerSpec`, `Feature`, `Inject`,
  `ResponseHeaders`, `RouterPolicy`, `Scoped`, `ServiceScope`,
  `export_contracts` and `__version__`. The root no longer resolves optional
  integration names lazily. Before adopting 0.16.0, update imports of the
  removed names:

  | Removed root import | Replacement |
  | --- | --- |
  | `RpcChannel` | `fastapi_canon.integrations.websockets.RpcChannel` |
  | `Database`, `AlembicMigrations`, `TransactionLocks`, `run_alembic_environment` | `fastapi_canon.integrations.database` |
  | `ErrorRegistry`, `Problem`, `ErrorConfigurationError` | `fastapi_canon.error` |
  | `ConfigurationError`, `ErrorConfigurationError`, `FeatureConfigurationError`, `ResponseConfigurationError` | `fastapi_canon.exceptions` |
  | `CheckContext`, `CheckIssue`, `CheckReport`, `CheckResult`, `FeatureCheck`, `CompositionInfo`, `DependencyInfo`, `ErrorInfo`, `FeatureInfo`, `OperationInfo` | `fastapi_canon.diagnostics` |
  | `install_openapi_contracts`, `validate_openapi_contracts` | `fastapi_canon.openapi` |
  | `Contracts` | `fastapi_canon.contracts` |
  | `HTTPMethod` | `http.HTTPMethod` from the standard library |
  | `CanonRouter` | `fastapi_canon.APIRouter`, which accepts the same router options |
  | `ProviderFactory`, `ProviderSource`, `RouterFactory` | No replacement; annotate with `Provider \| Callable[[], Provider]` or `Callable[[], fastapi.APIRouter]` |

  All configuration errors are now defined in `fastapi_canon.exceptions`; class
  identity and the `ValueError` base are unchanged, so existing `except` clauses
  keep working once their imports are updated. Projects initialized with
  `AlembicMigrations` have a generated `migrations/env.py` that imports
  `run_alembic_environment` from the root; change that line to
  `from fastapi_canon.integrations.database import run_alembic_environment`.
  Modules other than the root, `error`, `diagnostics`, `exceptions`, `openapi`,
  `contracts` and the documented `integrations` facades are internal; see
  [public namespaces](docs/21-public-api.md#public-namespaces).

### Fixed

- `fastapi-canon check errors` analyzes operations declared on the shared
  `APIRouter` like those on `CanonRouter`, instead of reporting them as
  unsupported router declarations.
- WebSocket routes without an explicit resolver use Composition's Dishka
  container for injected services, including context hooks. Explicit resolvers
  keep precedence and provider scope cleanup is preserved.
- `fastapi-canon check errors --help` shows the error check's own options, and
  missing arguments report the public command name. `check` uses real
  subcommands for errors and composition.
- The concepts example passes `features=[...]` to `Composition`; the README's
  supported Python range renders correctly.
- SSE sync configuration uses `[tool.fastapi-canon.sse]` and
  `[[tool.fastapi-canon.sse.clients]]`. The old `tool.fastapi-streams` tables
  remain accepted for one transition release with a visible deprecation warning;
  rename them to the Canon tables, which take precedence when both exist.
  Regenerate SSE SDKs to migrate `.fastapi-streams.json` to
  `.fastapi-canon-sse.json`; old ownership is retained for cleanup, handwritten
  files are preserved, and check mode reports migration without writes.
- Generated TypeScript SDKs resolve endpoint wire names independently of their
  camelCase helper exports, including automatically named channel endpoints and
  explicit names such as `project_session`. Regenerate SDKs to pick up the fix.
- Handler conflicts are checked before error installation changes the app.
  Domain errors on ordinary WebSockets use an HTTP problem denial before accept
  when the server supports it; otherwise they close with 1008 (client failures)
  or 1011 (server failures), preserving the problem code as the close reason.
  RPC method failures retain their JSON-RPC problem envelopes.
- Composition validates contracts before opening lifespan resources and keeps
  the dependency container alive through feature and router cleanup.

### Migration

- Adopting `Scoped` is optional. For a single coroutine use-case call, replace
  `async with service_scope() as use_case: result = await use_case(...)` with
  `result = await scoped_use_case(...)`, after registering an APP-scoped
  `Scoped(container, UseCase)` provider. The constructor requires the APP
  container and a class with an asynchronous coroutine `__call__`; it rejects
  request/socket child containers, synchronous callables and async generators.
  Keep `ServiceScope` when several calls must share one scope/transaction, or
  when the service exposes ordinary methods instead of `__call__`. Each
  `Scoped` invocation has its own scope and, with Canon's Database providers,
  commits independently; splitting a previously shared transaction changes
  atomicity and is an application decision. Return materialized values rather
  than scoped resources or lazy ORM graphs. Commit/cleanup errors propagate
  before a result reaches the caller; no automatic retries, read-only mode or
  consistent-snapshot guarantee is added. Continue using the existing transport
  injection API (for example `FromDishka[Scoped[UseCase]]` for HTTP). `Scoped`
  itself does not change transport injection; the separate WebSocket/MCP
  `Inject[T]` additions and admission changes are described above.

- Use `from fastapi_canon import APIRouter` and
  `from fastapi_canon.integrations.websockets import RpcChannel` for a feature's shared
  HTTP, SSE, RPC and WebRTC declarations. Mount reusable channel groups with
  `router.include_channel(channel, path=...)`; the mount captures a snapshot, so
  later changes to the source group do not alter existing endpoints. Grouped
  methods share the mounted socket and its path context. For different project
  IDs, create separately bound SDK clients rather than passing an HTTP path
  argument to retarget an existing RPC connection. See [routers](docs/20-routers.md).
- If an application owns its framework exception handlers, set
  `ErrorOptions(include_validation_error=False, include_http_exceptions=False,
  include_unhandled_error=False)` on the composition. Otherwise remove conflicting
  handlers and let the composed catalog provide the normalized problem responses.
- Replace application-specific OpenAPI scripts and handwritten mounted RPC URL
  maps with the application export command or root Python API. Existing transport
  commands and standalone `RpcContract` sources remain supported; this addition
  does not require a breaking API or wire-format change.

## 0.15.0 - 2026-11-04

### Added

- Optional `fastapi-canon[mcp]` integration: explicit feature `McpMount` contributions,
  application `McpOptions` with `/mcp` and app-title defaults, and FastMCP-backed
  `McpServer` registration with compact Dishka `Inject[T]` annotations. Composition
  owns the MCP lifespan and isolated per-execution dependency cleanup.
- Installed-wheel and public-index smoke checks cover the optional MCP extra,
  including an HTTP tool call, injected input schemas and request-scope cleanup.

### Breaking changes

- Replace `@channel.subscription()` with `@channel.stream()`. The old decorator
  is removed without an alias. `AsyncIterator[T]` declares JSON message streams;
  `AsyncIterator[bytes]` declares binary frames. Binary input/output ports retain
  upload and duplex support. Use `content_type` and `input_content_type` only for
  binary transfers; message streams keep `raises=` and channel error declarations.
  Unconstrained `Any` and mixed raw-byte/message payloads fail at registration.
- Replace message-stream wire controls `<operation>.subscribe` and
  `<operation>.unsubscribe` with `<operation>.open` and `<operation>.cancel`.
  Control acknowledgements, data and terminal messages now use `streamId`.
  OpenRPC describes the operation in `x-rpc-streams`, including framing,
  direction, overflow and reconnect policy. Old control names and the old
  `x-rpc-subscriptions` contract are not accepted. Upgrade server and clients
  together and regenerate both language targets.
- Rename `RpcLimits.max_subscriptions` to `max_streams`; the default remains 100
  logical message streams per connection. The limit error code is now
  `stream_limit`. Binary sockets keep their existing
  independent lifecycle and limits.
- Generated Python message operations return an iterable stream resource. Prefer
  `async with client.jobs.progress(job_id=...) as stream:` followed by `async for`;
  entering opens the operation before waiting for its first value and leaving
  cancels it with cleanup. Direct iteration and explicit `aclose()` also work.
  Generated TypeScript message operations now return `Promise<RpcStream<T>>`:
  use `await using stream = await client.jobs.progress({ jobId: ... })` and
  `for await`. `close()` and loop exit stop that stream. Binary receive operations
  keep the same resource pattern. The common domain SDK also exposes managed
  resources for JSON-RPC message streams.
- Message-stream queue overflow is an explicit transport/consumer error rather
  than silent truncation. Passive notification overflow policies and counters
  remain available. Reconnect is still opt-in: `reconnect=True` / `reconnect: true`
  reopens active message streams with fresh IDs, on the replacement transport;
  old IDs are cancelled only on their issuing transport. Reopening restarts the
  source and does not guarantee replay or exact continuation. Retry deadlines,
  credential refresh, connection recovery, scoped errors, drain and binary
  backpressure remain supported.

## 0.14.0 - 2026-11-03

### Breaking changes

- Extend the public `Database` declaration with `check_migrations_on_startup`
  (default `True`) and `engine_context`. Deployments that own migration execution
  and validation can set `check_migrations_on_startup=False` on the same declaration
  used by the CLI. Explicit `db check` remains available and strict. Replace an
  engine instrumentation Dishka decorator, if desired, with
  `engine_context=SqlAlchemyInstrumentation(telemetry=telemetry,
  pool_name="backend")`, imported from
  `fastapi_canon.integrations.opentelemetry.sqlalchemy`. The immutable declaration
  creates a fresh context for each engine and exits before pool disposal,
  including failed startup. Custom context factories remain supported.
- Extend `AlembicMigrations` and `fastapi-canon db` with explicit
  `downgrade(engine, revision)` and `db downgrade <revision>`. Supply the target
  explicitly. Older targets are not compared with current model metadata;
  `require_current()`, `db check` and default startup validation still require
  application heads. Keep application-owned Alembic downgrade revisions and use
  application code compatible with the target schema.
- Make database installation and adoption requirements explicit in migration
  documentation: base `fastapi-canon` selects Dishka, FastAPI and Pydantic;
  `[database]` adds async SQLAlchemy and AnyIO; `[sqlite]` adds aiosqlite;
  `[postgres]` adds asyncpg; `sqlmodel` and `migrations` add SQLModel and Alembic
  respectively, on top of database dependencies. Select the extras your
  application uses, for example `fastapi-canon[postgres,sqlmodel,migrations]`.
  These dependencies were already optional in 0.13.0; this documents the required
  installation choices rather than introducing a dependency removal. Integration
  code remains in the same wheel. Applications can retain their own providers
  and lifespans; the database integration is opt-in, and `ServiceScope` remains
  independent of SQLAlchemy and Alembic.

### Added

- Bundle the progressive `build-canon-backend` skill with HTTP, resource,
  telemetry, transport and testing guides. Install it into a consumer project
  with `fastapi-canon skill install`; use `--destination` for a custom location.

## 0.13.0 - 2026-11-02

### Breaking changes

- Rename `RpcRouter` to `CanonWebSocketRouter` in imports and constructors, and
  `Telemetry.rpc_middleware()` to `Telemetry.websocket_middleware()`. The old
  names are removed without aliases. JSON-RPC channel, wire and generated-client
  contracts, including the established `rpckit.*` metric names, are unchanged.
- WebSocket controller calls without per-message trace metadata now start
  independent traces and link to the connection context instead of inheriting
  its trace. Explicit message context still parents the call, and handler work
  remains nested under it. Update trace queries that assumed all calls on one
  connection shared a trace ID. No client instrumentation is required.

- WebSocket server composition now uses `CanonWebSocketRouter` exclusively. Replace
  `RpcService` plus `create_router(service)` or `dishka_router(service)` with
  `CanonWebSocketRouter` and include it directly in `Feature(routers=[rpc])` or FastAPI.
  Replace `RpcRoutes(router, ...).mount(endpoint)` with options on `CanonWebSocketRouter`
  and its `socket()` or `stream()` declaration. Use `resolver=Dishka()` for
  Dishka, `context=async_dependency` for a connection context, and `serve=`
  for custom FastAPI handlers. The removed names have no compatibility aliases.
  See the WebSocket migration guide.

- `Composition` now accepts features only through the keyword-only
  `features: Sequence[Feature] = ()` option. Replace `Composition(tasks, notifier)`
  with `Composition(features=(tasks, notifier))`, or pass a list with
  `Composition(features=[tasks, notifier])`. Replace `Composition(*features, ...)`
  with `Composition(features=features, ...)`. Omission still means no features;
  declaration order, duplicate checks and the immutable tuple snapshot are
  preserved. Positional feature arguments now raise `TypeError`.
- Unhandled HTTP exceptions are diagnosed by the ASGI server after Starlette
  sends Canon's safe 500 response. Applications relying on the additional
  `fastapi_canon.error.handlers` traceback should retain `uvicorn.error` and route
  it through one application log handler. Use `Telemetry(logs=False)` when that
  server diagnostic should be the only exception log. Internally consumed
  response-validation and rendering failures still retain their Canon diagnostic.
- Composition-owned HTTP dependency scopes now end after response validation and
  before the response is sent. Remove application dependencies that duplicate
  this scope management. Streams and background tasks must open their own short
  `ServiceScope` instead of retaining request-owned resources. The minimum
  FastAPI version is now 0.121 for function-scoped dependency cleanup. WebSocket
  session/request scope behavior is unchanged.

### Added

- `CanonWebSocketRouter(path, channels=[...])` mounts one JSON-RPC WebSocket endpoint
  as a FastAPI router. Use it in `Feature(routers=[...])` and call its
  `contract()` method to export OpenRPC for the same channels.
- `Composition(features=features, request_logging=True)` emits structured completion/abort
  records on `fastapi_canon.access`, including route templates, sent status,
  streaming response duration, Canon problem codes and available server-span IDs.
  It defaults to disabled and works without the Canon OTel extra.
- The reference telemetry demo exports ordinary Python service logs and request
  records through one OTLP path to Loki, with provisioned Loki/Tempo links in both
  directions for the distributed tasks-to-notifier request.

- Optional `Database` integration with SQLite/aiosqlite and PostgreSQL/asyncpg,
  app-owned engines, request-owned sessions, commit on successful scope exit,
  rollback on exceptions/cancellation, and SQLModel session support. SQLite
  connections enforce foreign keys and explicit transaction control.
- `ServiceScope[Service]` for workers and long-lived operations that need a
  fresh, short dependency scope using the same application providers.
- Application-owned Alembic revisions through `AlembicMigrations` and
  `fastapi-canon db init|revision|upgrade|check`. The application checks revision
  heads at startup; applying migrations remains an explicit deployment step.
- Typed custom-session factory aliases and injectable PostgreSQL transaction
  advisory locks. SQLite rejects unsupported advisory locking unless omission is
  explicitly configured. Owned table/column presence is checked even behind a
  current revision; existing schemas are repaired with forward migrations.

### Development

- Extend post-upload public-index verification to the database, SQLite,
  PostgreSQL, migrations and SQLModel extras, including SQLite transactions and
  Alembic upgrades, across twelve installation combinations.

### Documentation

- Add a consolidated 0.12-to-0.13 upgrade guide covering composition, WebSocket
  routing, HTTP scope ownership and telemetry migration.
- Align current dependency requirements, integration installation guides and
  the seventeen-combination installed-wheel matrix with the prepared release.
  Keep published-version records separate from unreleased source APIs.

## 0.12.0 - 2026-11-02

### Breaking changes

- Composition's Dishka containers now reserve `Telemetry` for the application
  configuration, in every contributed component. Remove custom `Telemetry`
  bindings; inject the composition's instance instead. Without composition
  telemetry, infrastructure receives `Telemetry.disabled()`. In standalone
  containers, explicitly add `options.provider()` (or
  `Telemetry.disabled().provider()`). SDK providers remain borrowed.
- `instrument(Port, OtherPort, ...)` now requires at least one positional port
  and always returns a tuple of immutable declarations, including for a single
  port. Shared `expected` and `component` options apply to every port in the call.
  Replace `Feature(instrumentation=[instrument(Port)])` with
  `Feature(instrumentation=instrument(Port))`. Combine ports with the same options
  in one call; use `instrumentation=[*instrument(FirstPort),
  *instrument(SecondPort, expected=(ExpectedError,))]` for distinct groups.
  Replace `instrument(port=Port)` with `instrument(Port)`.
- HTTP requests excluded by `Telemetry.exclude` now also suppress participating
  downstream OpenTelemetry instrumentation, such as HTTPX, for the request's
  execution context. Remove application middleware that duplicates this
  suppression or re-evaluates the same exclusion predicate. Native HTTP telemetry
  and Canon ports also respect inherited OpenTelemetry suppression; HTTP-only
  suppression leaves port instrumentation enabled. WebSocket/RPC exclusion
  configuration is unchanged. The `otel` extra now includes the OpenTelemetry
  instrumentation package for its public suppression helpers.
- Remove `fastapi_canon.testing.telemetry.SpanCapture` from the distribution.
  Applications should maintain their own trace-capture fixture using the
  OpenTelemetry SDKÃƒÂ¢Ã¢â€šÂ¬Ã¢â€žÂ¢s in-memory exporter; the repository fixture provides an example.

### Added

- Explicit, lifetime-scoped `instrument_httpx(client, telemetry)` and
  `instrument_sqlalchemy(engine, telemetry)` adapters in their documented
  integration modules. Both respect application-local signal settings and
  request suppression and remove only their own instrumentation. HTTPX/HTTPX2
  reuse the public contrib per-client API; SQLAlchemy uses engine-local event
  listeners without wrapping factories or changing global instrumentors.
- Opt-in `otel-httpx` and `otel-sqlalchemy` extras, including SQLAlchemy's asyncio
  dependencies for sync/async engine support. Resource and SDK lifecycle
  remains application-owned. URLs, SQL text and exception messages are omitted
  by default; `capture_url=True` and `capture_statement=True` explicitly opt into
  potentially sensitive text. Headers, bodies and SQL parameters are not captured.
- Engine pool observations independent of query/request suppression, plus
  installed-wheel FastAPI bridge checks against 0.143.0 and the locked version.
  Native configuration drift now fails before application installation.

### Development

- Build Canon directly from the repository root. Source lives in `fastapi_canon/`;
  tests, examples and integration guides no longer live in separate package
  projects. Run development commands from the root after `uv sync --frozen
  --all-groups` and `pnpm install --frozen-lockfile --ignore-scripts`. Public imports,
  extras and wire contracts are unchanged.

- Public-index release verification also installs the new `otel-httpx` and
  `otel-sqlalchemy` extras and exercises their resource adapters.

## 0.11.0 - 2026-11-01

This release replaces provider-level telemetry declarations with feature-owned
instrumentation and includes the generated Python RPC client fix below.

### Breaking changes

- Remove `fastapi_canon.integrations.opentelemetry.observe` without an alias.
  Replace Provider class declarations with `Feature(instrumentation=[
  instrument(Port, expected=(ExpectedError,)), ...])`, importing `instrument`
  from the same integration. Remove telemetry-only providers/features; spans now
  use the feature declaring their instrumentation as `canon.feature`. For named
  Dishka bindings, pass `component="name"` to `instrument`. Composition creates
  decorators only when telemetry is enabled; the original providers remain
  usable directly in Dishka containers.

### Added

- Instrument asynchronous `__call__` use cases, including inherited methods,
  with the same span, metric, exclusion, exception-privacy and cancellation
  contracts as public async port methods. Span names use `UseCase.__call__`.
- Immutable instrumentation declarations and application-local generated
  decorators allow one feature/provider instance to be reused by enabled and
  disabled applications without sharing instrumentation state.

### Changed

- Expand the README and guides with core HTTP contracts, generated domain SDKs,
  shared problem handling and source error-contract checking examples.
- Workspace TypeScript tooling uses the root-pinned pnpm version and one shared
  `pnpm-lock.yaml`. For source development, use Node.js 24 and run
  `pnpm install --frozen-lockfile --ignore-scripts` at the workspace root; replace
  package-local npm commands with the pnpm commands in the contributing guide.
  Published Python runtime dependencies are unchanged.

### Fixed

- Generated Python RPC clients keep their undocumented error dispatch tables
  private and import problem classes through the existing runtime package facade.
  Regenerate clients to remove Smelt SMT319/SMT320 findings. Declare application
  errors in the service contract; dispatch tables are not consumer extension
  points. Error class exports and wire behavior are unchanged.
- The publication job installs the shared TypeScript tooling before verifying
  public-index installs, so generated-client compilation can run after upload.

## 0.10.0 - 2026-11-01

### Breaking changes

- Regenerated TypeScript HTTP clients return `undefined` for bodyless success
  responses, `null` for JSON null, and a JSON-or-void union for mixed success
  statuses. Regenerate SDKs and remove checks for `null` that meant "no HTTP
  response body"; await bodyless calls normally or check for `undefined`.
  Empty JSON and unexpected bodies for bodyless contracts now raise
  `ProtocolError`; handle that error instead of accepting a silent null value.
- Regenerated Python HTTP clients validate the response schema for the actual
  status, with exact codes taking precedence over `2XX`. Empty JSON, bodies on
  bodyless responses, and payloads matching only another status now raise
  `ProtocolError`. Regenerate SDKs and correct those server responses instead of
  relying on their previous acceptance. Required query/header parameters cannot
  be null; provide a non-null value. Optional null parameters continue to be
  omitted.

- Rename the console command from `canon` to `fastapi-canon`, including all
  transport and check subcommands. Update scripts and CI invocations; the Python
  module entry point remains `python -m fastapi_canon`. Common generation uses
  `fastapi-canon.toml` with `[codegen]`, or `[tool.fastapi-canon.codegen]` in
  `pyproject.toml`. Move version, sources and targets into that codegen section.

- Use the resolved RFC 9457 `type` URI as the discriminator for Canon's compiled
  same-status HTTP problem unions. Regenerate clients and update schema consumers
  that expected `propertyName: code`; `code` remains a stable Canon extension.
  A union with ambiguous type identities, including a domain `about:blank`
  variant combined with a generic problem of the same status, now fails schema
  compilation. Give business-specific problems distinct, stable type URIs.
- `Problem.status` is optional for embeddings and only accepts an integer when
  present. Callers reading it directly must handle `None`; do not pass booleans,
  numeric strings, or floats. HTTP responses still emit their actual status.
- `Problem.as_dict()` preserves explicitly null extension values while omitting
  absent `status`, `detail`, and `instance`. HTTP schemas describe optional
  `detail` and `instance` as strings; omit absent values instead of emitting null.
- Use one Canon 0.10.0 version across the workspace and generated artifact
  metadata.

- Canon streams now send terminal `canon.problem` or `canon.complete` events.
  Declare processing errors with `stream_raises=` and update manual consumers to
  stop on either terminal event. Raw `StreamRouter` behavior is unchanged.
- Regenerated SSE clients raise `ProblemError` for HTTP problem responses and
  terminal stream problems. Catch that class instead of `HttpError` for problem
  bodies. Unexpected EOF without completion is a transport error for Canon
  streams. Regenerate Python and TypeScript clients after upgrading.
- `ProtocolDefinitionError` now shares Canon's `ErrorConfigurationError` base.

### Added

- Shared `Error` definitions in RPC channel and operation `raises=`, with
  `error_registry=` on `RpcChannel`. Canonical domain failures use JSON-RPC
  `error.data.problem`, retaining the numeric JSON-RPC error code and message.
- RPC routes contribute channel catalogs to composition. Export RPC contracts
  with `service.contract(..., app=app)` to use composition's resolved type URIs.
- SSE profile version 1, declared terminal problem schemas, safe processing
  failure handling, generator cleanup, and explicit successful completion.
- Python and TypeScript SDK problem/error runtimes from a common source;
  `ProblemError.problem`, `TransportError`, and `ProtocolError`, plus known RPC
  error subclasses selected by type URI. Unknown problems preserve extensions.
- Generated Python RPC calls/subscriptions validate parameter objects by wire
  aliases, including all-required parameters, so shared DTOs use one mapping.
- Typed RPC method decorators and default-context endpoints preserve normal
  application type inference. The executable API example is checked with mypy.
- An executable example defining one error and registering it with HTTP, SSE,
  and RPC, and a root decision record for future implementation work.

- Version-1 `fastapi-canon generate` configuration and a common operations/model
  plan for OpenAPI, OpenRPC and WebRTC sources, with live export, saved/offline inputs,
  read-only drift checks, explicit identity/name conflict resolution and one
  ownership manifest per SDK output.
- A generated domain facade (`client.projects.get/cancel/events`) with a JSON
  HTTP binding, internal SSE/JSON-RPC/socket bindings, TypeScript WebRTC sessions,
  shared canonical model declarations and one common error runtime per output.
  Connections are lazy; injected clients remain caller-owned.

- Explicit `include-operations` and `exclude-operations` on common codegen
  sources, applied before model planning and binding generation. Adopt part of
  an existing OpenAPI/OpenRPC/WebRTC contract without modifying the export;
  original input hashes and selection settings remain in the SDK manifest.

### Fixed

- Generated TypeScript HTTP clients omit optional null query/header parameters,
  give exact response statuses precedence over `2XX`, and wrap connection
  failures while reading response bodies in `TransportError`, including problem
  responses. Explicit cancellation retains its native abort error.
- Release notes include consecutive older unreleased changelog sections, so
  upgrading from published 0.8.1 to 0.10.0 includes the unpublished 0.9.0 package
  and telemetry migrations below.

- Enforce architecture and test-quality policies with pinned Smelt in the
  workspace gate, pre-commit and CI. Mirror focused HTTP tests, bound async waits
  and compiler subprocesses, and make generated-output and async outcomes explicit.

- Generate Python validation for valid string patterns using lookarounds or
  backreferences, including decimal-string schemas from earlier Pydantic
  exporters. Compiled Python patterns preserve validation in fields and aliases.
- Preserve literal discriminator fields through nested union aliases, including
  variants with several tag values, so generated Python SDKs import and validate.

To adopt the common workflow, configure `codegen.sources`/`codegen.targets` in
`fastapi-canon.toml` and choose a fresh SDK output. Specialized generator commands and their manifests
remain available. See `docs/problems.md` and the root codegen guide.

## 0.9.0 - unreleased

### Breaking changes

- Consolidate SSE, WebSocket RPC/sockets and WebRTC into the `fastapi-canon`
  distribution. Replace dependencies on `fastapi-streams`, `fastapi-rpckit` and
  `fastapi-webrtc` with Canon's `sse`, `websockets` and `webrtc` extras. Replace
  `fastapi-canon[streams]` with `fastapi-canon[sse]`. All transport source and
  generator resources ship in the same wheel; extras select dependencies.
- Migrate imports to `fastapi_canon.integrations.sse`,
  `fastapi_canon.integrations.websockets` and `fastapi_canon.integrations.webrtc`.
  Their public exports include `CanonStreamRouter` and `CanonWebRtcRouter`.
  Update short `fastapi_canon.sse`, `.websockets` or `.webrtc` paths from earlier
  prepared snapshots. Replace the published `fastapi_canon.integrations.streams`
  path with `fastapi_canon.integrations.sse`. WebSocket framework adapters now
  live under `fastapi_canon.integrations.websockets.adapters`; update former
  `fastapi_rpckit.integrations` imports to that prefix. The former top-level
  modules and console scripts are removed. Use `fastapi-canon sse`,
  `fastapi-canon websockets` and `fastapi-canon webrtc` for generator commands.
- Regenerate clients: generator metadata now uses the unified Canon version. Existing
  generated layouts, contract formats and transport behavior are retained,
  including JSON-RPC 2.0 and `fastapi-webrtc.v1`. Socket binding entry points move
  to `fastapi_canon.integrations.websockets.socket_bindings`; update binding
  package metadata.
  See the [package migration guide](docs/24-upgrading.md) for commands.
- Extend the public `Composition` constructor with `telemetry=`. Update wrappers
  or signature snapshots that mirror this constructor. Existing compositions
  without telemetry keep their behavior. To opt in, install `fastapi-canon[otel]`
  and pass `Telemetry(...)`; register `observe(Port)` as a Dishka Provider class
  attribute beside the binding it decorates. `Feature` requires no new metadata.

### Added

- Return unified development and future releases to `mathisarends/fastapi_canon`
  with the complete imported Git history. Update package links and publisher
  configuration; preserve historical release evidence in its original repository.
- One `fastapi-canon` command and `python -m fastapi_canon` entry point, including
  `fastapi-canon check errors`. Root CLI help loads no transport generators.
- Optional `codegen`, `aiortc` and `otel` dependencies in Canon.
  Native engine and generation dependencies remain absent from the base install.
- Fresh-wheel checks for the base package, each feature, codegen-only and
  combined installations, including minimum dependency profiles.
- Optional, exporter-free OpenTelemetry integration using FastAPI >=0.143 native
  telemetry and application-owned providers. Core retains FastAPI >=0.115.
- Dishka decorators for public async port methods, expected-exception events,
  optional port-duration histograms, and scope/caching/finalizer preservation.
  Port wrappers capture no argument values or exception messages/stack traces.
- Native HTTP server-span Problem Details enrichment with `canon.problem.code`;
  only 5xx set `error.type` and error status. Document the separate behavior of
  FastAPI's endpoint spans for propagated domain exceptions.
- Explicit WebSocket middleware helper forwarding application providers, isolated
  `SpanCapture` testing helpers, reference endpoint trace contracts, and an opt-in
  two-service OTLP demo. See the [telemetry guide](docs/10-observability.md).

## 0.8.1 - 2026-10-25

[GitHub release and artifacts](https://github.com/mathisarends/canon/releases/tag/fastapi-canon-v0.8.1)
and [PyPI](https://pypi.org/project/fastapi-canon/0.8.1/).

- Update the optional Streams integration and development pin to 0.5.0 for the
  TypeScript `unknownEvents` option, `--diff` drift output, the config-driven
  `fastapi-streams sync` command and faster SSE line splitting in generated
  runtimes. Canon's public API and composition behavior remain unchanged; core
  imports continue to work without Streams, RPCkit or WebRTC.
- Streams 0.5.0 changes the connect timeout of SDK-owned generated Python HTTP
  clients. Regenerate stream SDKs and follow the
  [Streams 0.5.0 upgrade notes](https://github.com/mathisarends/fastapi_canon/blob/21c74910ea7304cb136af7bfb3953dcafcc2325d/docs/history/fastapi-streams.md) if a client
  relied on an unbounded connect time.

## 0.8.0 - 2026-10-25

[GitHub release and artifacts](https://github.com/mathisarends/canon/releases/tag/fastapi-canon-v0.8.0)
and [PyPI](https://pypi.org/project/fastapi-canon/0.8.0/).

### Breaking changes

- Extend the public constructor signatures with `CanonRouter(policy=...)` and
  `Composition(router_policy=...)`. Update wrappers or signature snapshots that
  mirror those constructors. Existing calls without policies keep their behavior.
  To migrate a shared router helper, create a `RouterPolicy` containing its
  `error_registry`, `dependencies`, and shared `raises`, then instantiate
  `CanonRouter(policy=...)` explicitly. Keep `route_class=DishkaRoute` on the
  declaring router. Use `Composition(router_policy=...)` to extend contracts
  across included feature routers; ordinary parent `raises=` remains local.

### Added

- Export immutable `RouterPolicy` for reusable HTTP prerequisites and their error
  contracts. Combine policy, router and operation declarations with the existing
  registry collision checks and identity-based error deduplication.
- Apply composition policies to nested HTTP/SSE operations without mutating
  reusable feature routers or walking FastAPI's internal route tree. Preserve
  FastAPI dependency behavior, combine same-status Problem schemas, and reject
  manual response collisions before installing the composition.
- Optional `python -m fastapi_canon.check_error_contracts` source checker for
  explicit application exceptions missing from direct CanonRouter error
  contracts. It follows typed services, helpers and FastAPI dependencies,
  accounts for supported exception handling and inheritance, and reports
  unresolved paths as incomplete analysis. Warning output is the default;
  strict CI modes and JSON reports are opt-in.
- Reuse source-checker function summaries and inheritance results within each
  invocation, preserving error paths and incomplete-analysis diagnostics. Add a
  reproducible benchmark for source-processing and full-command timings.

### Fixed

- Mark annotated module reassignments as incomplete source analysis, preventing
  later declarations from hiding a missing route error contract or creating a
  false gap for an already registered contract.
- Report expanded `ErrorRegistry(**config)` arguments as incomplete instead of
  treating an unresolved catalog as empty and reporting missing error mappings.

## 0.7.0 - 2026-10-24

[GitHub release and artifacts](https://github.com/mathisarends/canon/releases/tag/fastapi-canon-v0.7.0)
and [PyPI](https://pypi.org/project/fastapi-canon/0.7.0/).

### Breaking changes

- Pin the optional `fastapi-canon[webrtc]` integration to WebRTC 0.3.0. Custom
  engines must use its public `StrEnum` types and keyword-only engine/channel
  options; follow the
  [WebRTC migration notes](https://github.com/mathisarends/fastapi_canon/blob/21c74910ea7304cb136af7bfb3953dcafcc2325d/docs/history/fastapi-webrtc.md#030---2026-10-24).
  Canon core and the Streams integration keep their existing behavior.

## 0.6.0 - 2026-10-20

### Breaking changes

- Add the optional `fastapi-canon[webrtc]` integration against WebRTC 0.2.0.
  Use `fastapi_canon.integrations.webrtc.CanonWebRtcRouter` with the existing
  `error_registry` and router/session `raises` declarations. Include failures
  from dependencies explicitly. Existing plain `WebRtcRouter` use remains valid.

### Added

- Export registered admission Problem Details in the WebRTC contract and generated
  session descriptor, using the composed registry's type URIs and exact Error
  objects. `raises` documents failures without restricting runtime mapping.
- Validate declarations against the existing registry and map dependency/factory
  failures before peer allocation. Export with `build_contract(app)` after
  composition to use the application's problem type URIs. Follow the
  [WebRTC admission guide](https://github.com/mathisarends/fastapi-canon/blob/3901d217da91efd32e4f3c79bfaf1219d9310ea6/docs/11-webrtc.md) when migrating a plain router.

## 0.5.5 - 2026-10-20

- Preserve feature-router lifespans when composing application dependencies or
  feature lifespans. Routers now complete shutdown before feature resources and
  the Dishka application container are closed. Router `on_startup`/`on_shutdown`
  handlers still run exactly once, including when the app has its own lifespan.

## 0.5.4 - 2026-10-18

- Update the optional Streams integration and development pin to 0.4.0 for
  always-present SDK manifest provenance and optional error-decoder recipes.
  Canon's public API and composition behavior remain unchanged.
- Regenerate stream SDKs once and commit the updated provenance manifest before
  running drift checks; follow the
  [Streams 0.4.0 upgrade notes](https://github.com/mathisarends/fastapi_canon/blob/21c74910ea7304cb136af7bfb3953dcafcc2325d/docs/history/fastapi-streams.md).
- Generate absolute commit-pinned changelog links in published release notes.

## 0.5.3 - 2026-10-18

- Update the optional Streams integration and development pin to 0.3.1 for
  generated Python runtime efficiency and additive diagnostic-report provenance.
  Canon's public API and composition behavior remain unchanged; core imports
  continue to work without Streams or RPCkit.
- Regenerate stream SDKs to adopt runtime improvements; follow the
  [Streams 0.3.1 upgrade notes](https://github.com/mathisarends/fastapi_canon/blob/21c74910ea7304cb136af7bfb3953dcafcc2325d/docs/history/fastapi-streams.md).

## 0.5.2 - 2026-10-18

- Update the optional Streams integration and development pin to 0.3.0 and align
  installation examples. Canon's composition/runtime API is unchanged.
- Consumers regenerating Python stream SDKs must follow the stricter request
  validation and diagnostic migration in the
  [Streams 0.3.0 changelog](https://github.com/mathisarends/fastapi_canon/blob/21c74910ea7304cb136af7bfb3953dcafcc2325d/docs/history/fastapi-streams.md).

## 0.5.1 - 2026-10-18

- Source preparation passed workspace CI, independent wheel matrices and the
  package release dry run. See the [release process](docs/93-releases.md).

- Pin the optional Streams integration and development tooling to 0.2.0.
  Regenerated Python SDKs now enforce supported scalar constraints; follow the
  [Streams upgrade notes](https://github.com/mathisarends/fastapi_canon/blob/21c74910ea7304cb136af7bfb3953dcafcc2325d/docs/history/fastapi-streams.md). Canon core remains
  independent of Streams and RPCkit.

- Correct Streams integration installation examples to match the pinned dependency.

## 0.5.0 - 2026-10-17

### Added

- Public `HTTPMethod` string enum, re-exported from Python's `http` module for
  explicit method lists on REST and stream endpoints.
- Optional `CanonStreamRouter` in `fastapi_canon.integrations.streams`, combining
  native fastapi-streams GET/POST SSE generators with canon's error registry,
  router-wide and local `raises=`, and RFC 9457 HTTP problems from dependencies.
  `Feature` automatically discovers its registry; full native SSE event schemas
  are retained for Python and TypeScript client generation.
- A `streams` extra pinned to `fastapi-streams==0.1.0`, with
  independent core imports and a separate codegen development group.
- An integration API guide in `docs/streams.md` and an executable streaming
  example with Dishka-injected request services, documenting installation,
  HTTP method selection, client generation, and the boundary between
  pre-response HTTP problems, in-stream business error
  events, and transport failures.
- Workspace integration checks, both client generators, and clean-wheel core
  runtime checks without Streams. Imported upstream workflow files are historical;
  the root workflow owns CI in the monorepo.

### Changed

- Develop in `mathisarends/canon` and point package metadata to its package and
  documentation directories. Publish Streams 0.1.0 before Canon 0.5.0 because
  the optional integration pins that version.
- Consumers moving from Streams 0.0.1 must regenerate SDKs and follow its
  single-value enum and reserved error-alias migrations.

## 0.4.0 - 2026-09-10

### Added

- Added `validate_openapi_contracts(app)` and `Composition.validate(app)` as
  intention-revealing OpenAPI contract validation entry points.
- Added `install_openapi_contracts(app)` for low-level success-only
  applications. `Composition` installs the compiler automatically even when no
  error registry exists.

### Changed

- Renamed the `CanonRouter` registry parameter from `errors=` to
  `error_registry=` to distinguish the available error catalog from the
  router-level and operation-level errors declared through `raises=`.
- `Feature` now collects error registries from its direct `CanonRouter`
  contributions when `errors=` is omitted. Identical registry contributions
  across features are merged once.

### Fixed

- Made `CanonRouter` success responses self-contained so standalone JSON and
  bodyless routes no longer expose internal `x-fastapi-canon-success` metadata
  or retain FastAPI's generated JSON content.

## 0.3.0 - 2026-09-10

### Added

- Added `CanonRouter` as the canonical route declaration API, with composable
  router-level and operation-level `raises=` declarations plus a first-class
  `response=` success contract. The lower-level response compilers remain
  supported for ordinary FastAPI routers and migrations.
- Added `CanonResponse.responses()` so success-only routes can declare and
  compile response contracts without an empty `ErrorRegistry`.
- Added `ResponseConfigurationError` for FastAPI `response_model` declarations
  that conflict with a bodyless `CanonResponse`.

### Changed

- Compile response contracts from generated OpenAPI operations through the
  documented `app.openapi` hook, removing internal route-tree traversal and
  route-list copying during installation preflight.
- Validate application-level operation contracts at OpenAPI generation time.
  Plain `APIRouter` declarations no longer inspect runtime status or response
  models; use `CanonRouter` for explicit declaration checks. Hidden routes are
  outside document-level validation.

- Renamed the public success contract from `Response` to `CanonResponse` to
  avoid collisions with response classes commonly used in FastAPI routers.

### Fixed

- Bodyless non-204 success contracts now suppress FastAPI's generated JSON
  response without requiring a matching `response_class` on the route.

## 0.2.0 - 2026-09-10

### Added

- Required feature names and feature-aware composition diagnostics.
- Composition-level `router_factory` support for shared prefixes, tags,
  dependencies, and custom `APIRouter` subclasses.
- Lazy Dishka provider construction from provider classes and zero-argument
  factories.
- Reusable normalized HTTP exception contracts through
  `ErrorRegistry.responses(http_statuses=[...])`.
- Immutable success response contracts through `Response` and the `json()`,
  `empty()`, `stream()`, `binary()`, and `sse()` constructors.
- Combined success, domain-error, and normalized HTTP documentation through the
  `success=` argument to `ErrorRegistry.responses()`.

### Changed

- OpenAPI compilation replaces FastAPI's generated success media type when a
  `Response` contract is declared.
- Documentation now defines composition ownership of the generated Dishka
  container and safe handling of public Problem Details fields.

### Fixed

- Manual FastAPI response definitions without canon metadata are accepted.
- SSE, PDF, readiness, and other non-problem response contracts remain valid
  when an error registry is installed.
- Domain codes that conflict with generated `http_<status>` discriminator values
  are rejected during response compilation.

## 0.1.0 - 2026-09-10

### Added

- Immutable feature composition for FastAPI routers, Dishka providers, error
  registries, exception handlers, and lifespans.
- RFC 9457 Problem Details rendering shared by runtime handlers and OpenAPI.
- Domain, validation, HTTP exception, response-validation, and unhandled-error
  normalization.
