# Changelog

All notable changes to `fastapi-canon` are documented in this file.

## Unreleased

### Breaking changes

Start with the [upgrade steps](docs/24-upgrading.md#update-an-application).
For generated clients, check [SDK targets and files](#sdk-targets-and-files)
before regenerating, then update [names and fields](#sdk-namespaces-and-fields),
[credentials](#credentials-and-lifecycle) and [error handling](#client-errors).

#### Routers and features

- WebSocket `ServiceScope[T]` and `Scoped[T]` reuse the connection's SESSION
  services. Register resources that need a fresh instance per call at REQUEST scope.

- Move HTTP, MCP and WebSocket operations from the router returned by
  `Composition(router_factory=...)` to a router in `Feature(routers=[...])`.
  Move `websocket=` to `Composition(websocket=...)` for a shared endpoint
  or a feature router for a dedicated connection. See [composition](docs/05-composition.md).
- Pass a sequence of routers to `include=` and a sequence of errors to
  `raises=`. Catch `ConfigurationError` for invalid declarations.
- Replace `router.include_routers(a, b, tags=["shared"])` with
  `Router(include=[a, b], tags=["shared"])`. For options specific to just these
  children, put the new router in the parent's `include=` list.
- Read `feature.routers` instead of `feature.all_routers`. Declare methods and
  message streams with `router.ws` and include children with `Router(include=[...])`.
  WebSocket mount state and operation groups are private.
- Rename the `RouterOptions`, `RouteOptions`, `APIRouteOptions`,
  `IncludeRouterOptions` and `WebSocketOptions` TypedDict imports to
  `RouterKwargs`, `RouteKwargs`, `APIRouteKwargs`, `IncludeRouterKwargs` and
  `WebSocketKwargs`. Use `WebSocketKwargs` for `WebSocket`, `SocketRouteKwargs`
  for `router.socket` and `StreamRouteKwargs` for `router.stream`.
  Keep `ErrorOptions` and `BackgroundOptions` as values.
- Always call decorators, including `@gate()`, `@router.ws.method()`,
  `@router.ws.stream()`, `@router.mcp.tool()` and `@router.mcp.prompt()`.
  For a separate handler, use `router.ws.method()(handler)`. Pass an explicit
  local name with `name="read"` instead of a positional string. Keep the MCP
  resource URI and socket or stream path positional.
- Pass options before the handler, for example `router.mcp.tool(requires=gate)(f)`
  in place of `router.mcp.tool(f, requires=gate)`. Apply the same change to
  `mcp.prompt`, `ws.method` and `ws.stream`.
- On `@router.socket` and `@router.stream`, `name=` now changes the operation
  name relative to the router namespace. Remove it to keep the function name.
  Dedicated connection names follow their paths. Check the exported contracts
  and regenerate clients. HTTP and SSE `operation_id=` remain absolute.
- Rename [feature arguments](docs/05-composition.md#integrations) and attributes
  `errors`, `mcp` and `background` to `raises`, `mcp_mounts` and `jobs`, respectively.
  Keep `Composition(errors=..., mcp=...)` and `build(app, background=...)`.
- Replace `@authenticated(error=login_required)` with
  `@authenticated(denied=login_required)`. Keep `Error(error=ExceptionClass, ...)`.
- Replace `WebSocket(path, connection="dedicated")` with `WebSocket(path, session=True)`.
- `@router.stream(content_type=...)` → `@router.stream(media_type=...)`.
- `@router.stream(input_content_type=...)` → `@router.stream(input_media_type=...)`.
- `contentType` → `mediaType` and `inputContentType` → `inputMediaType` in
  `x-canon-binary-streams`. Export contracts again. The generator rejects the old keys.
- Regenerate WebSocket clients. Their binary stream endpoints use `media_type` and
  `input_media_type`, or `mediaType` and `inputMediaType` in TypeScript.

Move WebRTC sessions onto [routers](docs/11-webrtc.md) before constructing
`Composition` and regenerate viewer clients. Check for duplicate sessions if
you register handlers after creating a `Feature`.

| Before | Replacement |
| --- | --- |
| `@webrtc(path)` | `@router.webrtc(path)` on an async generator that yields one peer |
| `Feature(webrtc=[video])` | `Feature(routers=[router])`. Remove duplicate prefixes, gates and errors. |
| Viewer group from `Feature.name` | Set `Router(namespace=...)` to retain that group. Read the full ID from `webrtc.json` session `name`. |

#### MCP permissions and endpoints

- Set the OAuth provider's `base_url` (or a remote provider's explicit
  `resource_base_url`) to the public mount URL including any prefix, such as
  `https://example.org/api/mcp`. The composition check rejects mismatched paths.
- Handle explicit HTTP 4xx denials as `http_401`, `http_403` or the corresponding
  status code in MCP errors.
- Replace `auth=` on MCP tools, resources and prompts with a `requires=` gate
  that checks the caller's permissions. Gates protect calls and leave operations
  visible in listings. Keep endpoint authentication on [`Mcp(auth=...)`](docs/12-mcp.md#authentication).
- In MCP middleware, catch `DeclaredMcpError` instead of `DeclaredToolError`,
  `DeclaredResourceError` or `DeclaredPromptError`.
  It covers tools, resources and prompts.
- Rename MCP operations that expose the same name. `build()` and
  `check composition` now reject them with `canon.mcp.E004`. For example, `count`
  on `Router(namespace="tasks.admin")` and `admin_count` on
  `Router(namespace="tasks")` both expose `tasks_admin_count`.
- Add the composition prefix to MCP client URLs. With
  `Composition(prefix="/api/v1", mcp=Mcp())` the endpoint moves from `/mcp` to
  `/api/v1/mcp`. Remove the prefix from `Mcp(path=...)` if you repeated it there,
  and add it to the `base_url` of an OAuth provider.
- Rename `Mcp(cache_ttl=60)` to `Mcp(cache_ttl_seconds=60)`. Keep the
  same value and `cache_scope=`. Clients still receive milliseconds.
- For OAuth-protected MCP endpoints, include the full public mount path
  in the provider's `base_url`. Remove any duplicate `/.well-known/`
  routes supplied by that provider from the parent app. Canon now serves
  them at the application root and rejects conflicts before installation.

#### Configuration and imports

- Catch `fastapi_canon.errors.ConfigurationError` for declaration failures,
  including invalid event streams, WebSocket options, handlers, dependency
  signatures, job settings and binary media types. Replace catches of
  `TypeError` for these checks. Catch `ResponseConfigurationError` for
  `CanonResponse`. Feature, protocol, integration and response failures no longer
  inherit from `ErrorConfigurationError`, which is specific to error declarations
  and catalogs. Catch `MissingDependencyError` separately for missing extras.
- Annotate composition settings with `WebSocket`, `Database`, `Telemetry`, `Mcp`
  and `WebRTC`. Use `Instrumentation` and `McpMount` for feature contributions.
  Replace imports of `WebSocketSettings` with `from fastapi_canon import WebSocket`.
  Runtime signatures use forward references for optional integrations.
- Import `Error` and `export_contracts` from `fastapi_canon`, and
  `ErrorConfigurationError` from `fastapi_canon.errors`. Replace
  `fastapi_canon.error.ErrorRegistry` with `Feature(raises=[...])` and
  `Composition(errors=ErrorOptions(...))`. Replace `contracts.OPENAPI` and
  `route_exporters` with `export_contracts(app).openapi` and
  `export_contracts(app).documents`.
- Read the installed catalog with `fastapi_canon.error.installed_catalog(app)`.
  In `Integration.providers(context)`, use `context.errors` as shown in
  [custom integrations](docs/21-public-api.md#custom-integrations).
- Read `Error.error` instead of `Error.exception`.
- Rename `ErrorOptions(registry_name=...)` to `ErrorOptions(catalog_name=...)`.
- On `ErrorOptions`, replace
  `include_validation_error` and `include_unhandled_error` with
  `include_validation_errors` and `include_unhandled_errors`.
- Catch `Disconnect` and `InputEnded` from `fastapi_canon.websockets`. Import
  test helpers explicitly from `fastapi_canon.websockets.testing`. Replace
  `MessageType` annotations with `TextSocket` or `BinarySocket`.
  In `websockets.codegen.bindings` use `BindingContext`, `ProtocolBinding` and
  `SocketBinding`. Use `str` for a protocol name. Replace `bind_sockets` and
  `load_binding` with the target's `bindings` list. Register plugins in the
  `fastapi_canon.websockets.socket_bindings` group instead of importing `ENTRY_POINT_GROUP`.
  Set `accepts_typed_messages = False` on raw protocol bindings and `True`
  on TypeScript bindings that accept decoded JSON messages.

#### Error codes and validation

- Regenerate OpenRPC and clients for WebSocket operations under a router with
  `raises=`. Check inherited error codes and socket close reasons. Move errors
  that apply to only one operation to its decorator.

- Treat invalid dates and times as `invalid_format` and email failures as
  `invalid_email`. Read `issues[].path` as wire fields and indices without
  Pydantic validator labels.

- Treat invalid WebSocket handshake inputs as 422 problems where HTTP denials
  are supported. Handle `1008` with reason `validation_error` on the close path.
  To keep a custom `WebSocketRequestValidationError` handler, disable
  `include_validation_errors` and redact rejected values in your handler.

- Regenerate contracts and clients and update [built-in error](docs/02-errors.md#built-in-errors)
  checks. Replace `internal_server_error` with `internal_error` and both
  `request_validation_error` and `invalid_params` with `validation_error`.
  Update problem type URIs and rename conflicting application codes. JSON-RPC
  retains the protocol numbers `-32603` and `-32602`.
- Read `issues` in HTTP, SSE and MCP failures and `error.data.details.issues`
  for JSON-RPC. Use `path`, `code` and `message` in place of pointers, parameter
  fields or raw validator fields. Handle `required` for a missing field.
  Typed sockets close with `validation_error` on bad input. Internal failures
  close sockets and binary streams with `internal_error`.
- Parse the JSON error message for undeclared failures and invalid arguments
  on router MCP operations, including those without gates or declared errors.

#### Logging and telemetry

- Remove the `activate_logging` import and replace
  `with activate_logging(logs, service=service):` with
  [`with logs.activate(service):`](docs/10-observability.md#workers-and-commands).
  Pass a service name or a `Service` instance.
- Replace direct imports of the internal `MaskSecrets` processor with
  `Redaction(...).processor()` from `fastapi_canon.logging`. For a custom
  structlog pipeline, place it after `format_exc_info` and before the renderer.
  Existing `Logging(redaction=...)` configurations need no changes.
- Update [access log](docs/10-observability.md#request-logging) queries to use
  `operation` for the WebSocket method, socket or binary stream name and
  `outcome` for its result.
  WebSocket `method` is `WEBSOCKET`. Only HTTP records carry `status`.
  Remove `operation`, `outcome`, `job_id` and `job_name` from custom logging
  fields and `include_extra` or rename them.
- Move `tracer_provider=`, `meter_provider=` and `logger_provider=` from
  `Telemetry` into `Telemetry(sdk=SdkProviders(...))`. Import both types from
  `fastapi_canon.integrations.opentelemetry`. Use `telemetry.sdk` on a resolved
  configuration to read its providers. Keep `shutdown=` on `Telemetry` only
  for cleanup outside an SDK factory. Pass a `SdkProviders(...)` instance.
  Remove duplicate shutdown calls around `container()`, `run()` and
  `run_background()`. Each invokes the callback after closing its services.
- Replace `fastapi_canon.websockets.adapters.opentelemetry.OpenTelemetry(...)`
  with `Telemetry(...).websocket_middleware(...)`. Set `tracing=`, `metrics=`
  and `sdk=` on `Telemetry`. Pass booleans for `connection_spans=`,
  `propagate_baggage=` and `record_exceptions=` and a callable or `None` for
  `exclude=` on the middleware. Unspecified WebSocket providers follow the
  app's tracer and meter. Supply a provider to override it for one connection.

#### Commands and check reports

- After a provider failure, expect WebSocket operations, WebRTC sessions
  and MCP namespaces with status `skipped`. Fix the graph before evaluating those checks.

- `check composition --app` now honors `fail-on` and `require-complete` from
  the local project. Adjust `[checks.composition]` if CI starts returning 1.

- If both `app` and `codegen.app` are set, keep the desired target in `app`.
  Generation now uses the same fallback order as inspection and export.

- Use `inspect --app module:app` and `check composition --composition module:composition`
  in place of positional targets. Set [`app`](docs/22-contracts.md#application-target-rules)
  once for a project. `--app` overrides it for one configuration.
- Remove `--factory` from `fastapi-canon inspect`. It accepts app factories without it.
- Replace `[database] target` with `app` for an application or synchronous factory,
  or `database` for a `Database` instance. Use the corresponding `db --app` or
  `db --database` option. Select only one configuration for `db`, `inspect` and
  `contracts export`.
- Use `fastapi-canon check errors` or `python -m fastapi_canon check errors` in
  place of `python -m fastapi_canon.checks`. Replace `--strict` with
  `--fail-on warning` and `[checks.errors] strict = true` with `fail-on = "warning"`.
  For the default threshold, remove `strict = false` or set `fail-on = "error"`.
- Rerun `fastapi-canon check errors src --fail-on warning --require-complete`
  and declare errors for [handlers registered by a call](docs/07-error-checking.md#transports),
  including `router.ws.method()(complete)`, `router.mcp.resource(uri)(read)`
  and `router.add_api_route(path, read)`.
- Move nested registrations to module level to clear `CAN003`. This includes
  helpers with `McpRoutes` or `WebSocketRoutes` parameters and untyped
  helpers called directly with `router`, `router.mcp` or `router.ws`.
- Handle exit 1 for incomplete coverage under `--require-complete` on both
  checks. Exit 2 indicates invalid input. Parse `schema_version` and
  `applications[].report` for JSON from either check, including direct roots
  and single configurations. See [check output](docs/23-checks-and-diagnostics.md#cli-and-json).
- Update consumers of `inspect_app()` and `fastapi-canon inspect --format json` to
  `schema_version` 3, which describes WebSockets and MCP in one snapshot.

  | Before | After |
  | --- | --- |
  | `inspect --websockets` | `inspect` |
  | `websocket_mounts` | `websockets` |
  | `kind` value `namespace` | `connection` |
  | `methods_added_after_mount` | `methods_added_late` |
  | `mounts` with `kind`, `path`, `authenticated` | `mcp_endpoints` with `path`, `authenticated` |
  | `MountInfo(kind, path, authenticated)` | `McpEndpointInfo(path, authenticated)` |
  | `Installer(mounts=...)` | `Installer(mcp_endpoints=...)` |

- Allow `mcp_operations` on features in the same snapshot. Extend tests that
  [list public operations](docs/23-checks-and-diagnostics.md#test-which-operations-are-public),
  because MCP operations were missing before.

#### Diagnostic names

- Use `canon.providers.E004` for missing WebRTC services. Reserve
  `canon.providers.E002` for WebSocket methods, message streams and gates.
- Match `CheckResult.name` and JSON check names by area. Replace
  `http.routers`, `http.paths` and `http.operation_ids` with `routing.routers`,
  `routing.paths` and `routing.operation_ids`. Replace `http.description`
  and `http.contracts` with `description.http` and `contracts.http`.
  Use `composition.installation` for `installation`, `integrations.*` for
  `integration.*` and `checks.feature:<feature>:<callable>` for feature
  checks (`checks.feature` when skipped).
- Replace `http.endpoint_dependencies`, `websocket.method_dependencies`,
  `webrtc.session_dependencies`, `mcp.dependencies`, `feature.lifespan_dependencies`
  and `middleware.dependencies` with `providers.http`, `providers.websocket`,
  `providers.webrtc`, `providers.mcp`, `providers.lifespan` and
  `providers.middleware` respectively. Keep the existing colon-separated details.

#### SDK targets and files

- In generator extensions, replace `problem_runtime("python")` with
  `python_problem_runtime()`. Use the SDK's `src/runtime/problem.ts` for TypeScript.
  Regenerate to use field translation with pre-ES2022 compiler libraries.

- Supply complete OpenAPI documents for HTTP and SSE targets. Add a valid
  `info.title` and `info.version` to saved contracts, resolve local references,
  and fix invalid paths and schemas before running `generate`.

- When filtering HTTP or SSE by tag or operation, remove imports and
  `model-names` entries for excluded schemas. Run `generate` without `--check`
  or `--diff` to update diagnostic reports.

- Keep the manifest when rerunning `write_generated_files`. It now protects
  unowned files by default. Choose distinct output paths even on filesystems
  that distinguish letter case. After an interrupted run, keep the `.pending`
  file in place and rerun generation.

- Use the default `app-sdk` [generator](docs/06-codegen.md#configure).
  Replace `generator = "websockets"` with `transports = ["websocket"]` and
  `generator = "sse"` with `transports = ["sse"]`. Omit `transports` for one
  SDK across all supported transports. WebRTC requires TypeScript.
- Set Python `output` to the directory containing the import `package`.
  Set `python-http-client = "httpx"` to keep HTTPX. Use `package-name` for
  npm and import the TypeScript package through `src/index.ts`. Set `client-name`
  to name the Python class or the TypeScript interface returned by `createClient`.
- For WebSockets, construct `TasksClient(url)` or call TypeScript
  `createClient({ baseUrl })`. Import socket bindings from
  `<package>.websocket.bindings` or `<package-name>/bindings/<module>`.
  Move handwritten `tsconfig.json` files aside before generating an npm package.
- For SSE, set `client-name = "Client"` to keep that class name. In
  TypeScript, read `event.runId` for `run_id`. In Python, handle invalid
  arguments at the method call. SDK-owned event streams allow idle reads
  and use a 10-second connect timeout. Pass `timeout_seconds` on the client
  or request to override it.
- Replace `generate --native` with named targets such as
  `generate --target web --target python`. In Python, pass `targets=("web", "python")`
  to `generate()`. Omitting the selection runs all targets, including external commands.
- Read `TargetConfig.package_name`, `include_bundles`, `include_tags`,
  `operation_names` and `model_names` as typed attributes in SDK tooling.
  Remove duplicate filter entries and keep model aliases only for the selected contracts.
- Use `fastapi-canon generate` instead of `websockets.codegen.generate_python_client`,
  `generate_typescript_client` or the transport-specific `write_files` helpers.
  Read `generation.generator_version` and `generation.schema_sha256` from the
  SDK manifest. Run `generate --check --diff` to preview removals before writing.
- Commit `.canon-app-sdk.json` in each SDK package. Keep existing SSE or
  WebSocket manifests in the package through the first run so Canon can
  replace only files it owns. Give Python targets distinct packages when
  sharing an output directory.
- Replace symlinks and directory junctions inside generated output with regular
  files and directories before regenerating. Check stale manifest entries too.
  Generation now stops before following such a link during cleanup.
- Regenerate Python SDKs to use package-relative imports. Import a client and its
  error types through the same package path, including any application prefix.
- Use explicit imports from generated Python packages. `from client import *`
  follows the SDK's `__all__` and excludes internal modules.
- Remove fetch options from WebSocket-only and WebRTC-only TypeScript clients.
  Import `WebSocketOptions` and connection types from the SDK root. Rename
  conflicting models with `model-names`. For HTTP helpers include `http` in
  `transports` and regenerate.

#### SDK namespaces and fields

- Use the exported Python `StrEnum` classes for string enums in HTTP models,
  including clients without event streams. Pass `ProjectStatus.READY` and
  use `status.value` for the wire string.

- Regenerate clients and update references to previously truncated Unicode
  names. TypeScript uses `größe` and `maßEinheit` for `größe` and `maß_einheit`.
  Keep the original spelling in wire data.

- Regenerate TypeScript clients to use `api.index`, `api.record` or
  `api.promise` as WebSocket namespaces. Use `model-names` to rename models
  that collide with WebRTC viewer types or WebSocket error exports.

- If two WebSocket names generate the same route key, rename one operation
  with `name=` or change its router namespace and regenerate. Generation
  now rejects collisions such as `task.list_items` and `task_list.items`.

- Use `Router(namespace="projects")` or a dotted operation ID to generate
  `api.projects.get()`. Unqualified operations are now direct members such as
  `api.health()`. Remove tag-based, `http`, `streams` and `websocket` prefixes
  from calls unless those names are declared. Import SDKs from their package
  root and regenerate the `namespaces/` modules in place of `features/`.
  Resolve duplicate names with distinct namespaces or `operation-names`.
- Regenerate SDKs and use TypeScript member names such as
  `api.projects.delete()` in place of `_delete()` or `delete_()`. Acronyms
  now follow the same casing in each transport, for example `parseUrl` in
  TypeScript and `parse_url` in Python. Update generated type imports such
  as `HTTPValidationError` to `HttpValidationError`. Use `value_1st` for Python names
  beginning with a digit. Use camelCase in TypeScript `connect()` and
  `endpoints.*()` arguments, keeping the URL template unchanged.
- Regenerate TypeScript clients and pass path, query and header parameters
  in camelCase across HTTP, SSE, socket URLs, binary streams and WebRTC.
  For example, use `get({ projectId: 42, includeMembers: true })` and
  `xRequestId` for `X-Request-ID`. Resolve conflicting aliases in the contract.
  URLs and header names sent to the service stay unchanged.
- Use camelCase in TypeScript SDK models, request bodies, response fields,
  error extensions, stream events and typed WebSocket messages. For example,
  replace `api.projects.cancel({ project_id: 1 })` with
  `api.projects.cancel({ projectId: 1 })` and `result.owner_id` with
  `result.ownerId`. Apply the same rule to union members inside arrays,
  tuples, objects and dictionary values. Keep dictionary keys, validation
  paths and raw JSON messages unchanged. Resolve field collisions before
  regenerating the SDK.
- Rename URL variables which map to a WebSocket connect option such as
  `lazy`, `reconnect` or `url`. Generation now reports collisions before it
  writes a client.

#### Credentials and lifecycle

- Replace Python SDK `ClientAuth(get_headers=...)` and `websocket_headers=`
  with `ClientAuth(get_credentials=...)`. Return a header mapping for each
  `AuthContext.transport`. Use `on_credentials_expired` to renew credentials
  or return `False` to keep this request's rejection. Concurrent requests can
  still renew. Handle `RuntimeError` when closing a Python client during
  renewal. Explicit task cancellation still raises `CancelledError`.
  A socket or binary stream
  can now retry its opening handshake once after renewal.
  For `transports = ["websocket"]`, drop HTTP-only constructor arguments.
- Regenerate Python clients and replace `await client.close()` and
  `await session.close()` with `await client.aclose()` and
  `await session.aclose()`. Use `aclose()` on generated sockets and binary
  streams and implement it on custom SDK transports. Native WebSocket
  factories still return sockets with `close()`.
- TypeScript clients implement `AsyncDisposable`. Include `ESNext.Disposable`
  in your compiler libraries for `await using`, or call `await api.close()`.
- WebSocket clients now borrow injected transports. Set `close_transport=True`
  or `closeTransport: true` when the client should close them. The SDK
  closes the connections it opens. After cancellation, await `aclose()` again
  to join cleanup. On shutdown, owned connections close directly and borrowed
  transports receive a best-effort stream cancellation.
- Import `WebSocketOptions` from the generated Python package. Configure
  shared connections on `Client(base_url, websocket=WebSocketOptions(...))`
  and opt into reconnecting a session with `connect(reconnect=True)`.
  Rename models or namespaces that collide with the new WebSocket exports.
  After a shared connection fails, a new call can open a fresh connection.
- Replace `with_transports(fake)` with `websocket=WebSocketAdapter(transports=fake)`
  and `withTransports(fake)` with `websocket: { transports: fake }` on the SDK.
  Sessions share one reader per injected transport. For `reconnect` or
  `on_state_change` / `onStateChange`, supply a socket factory instead.
  Sessions reject these options with an injected transport.
  Set `websocket` options on the client and supply credentials through `auth`.
  Shared connections open on first use. Open sessions with `api.terminal.connect()`.

#### WebSocket connections and streams

- In TypeScript, handle `WebSocketRefusedError` or `WebSocketFailedError`
  after the last buffered socket message when the server closes abnormally.

- On a closed client, catch `WebSocketConnectionLostError` when starting
  a message stream. Iteration over an already closed stream still ends normally.

- Wait for binary upload `end()` before closing. Handle `WebSocketClosedError`
  on local abort and `WebSocketFailedError` on a peer leaving with `1001`.
  Only server close `1000` confirms completion.

- Regenerate WebSocket clients. Use `ConnectionName` for `ServerName`,
  `connections` for address overrides and `connection` on endpoints, calls
  and routes. Rename `open_servers` / `openServers` to `open_connections` /
  `openConnections` and `WebSocketServerInfo`, `WebSocketServerVariable` and
  `ServerVariables` to their `Connection` equivalents. Keep `servers` in OpenRPC.
- Re-export OpenRPC and regenerate clients. Replace legacy event listeners
  with `@router.ws.stream()` and consume the resulting message stream.
  Drop `x-canon-notifications` and `x-canon-notification-types` from
  saved contracts. Read streams from `x-canon-streams`. Use
  `WebSocketStreamInfo`, `defineStream` and `messageStreams` for stream
  metadata. Custom transports implement
  `stream_messages()` / `streamMessages()` and optional
  `start_stream_messages()` / `startStreamMessages()`.
- Rename `notification_queue_size`, `notification_overflow`, `on_overflow` and
  `dropped_notifications` to `stream_queue_size`, `stream_overflow`,
  `on_stream_overflow` and `dropped_stream_messages` (camelCase in TypeScript).
  Use `WebSocketStreamOverflowHandler` for the callback. Replace `close` with
  the new default `error` or opt into `drop_oldest` for lossy updates.
  TypeScript binary queues use `binaryStreamQueueSize` in place of `streamQueueSize`.

#### Durations and timeouts

- Regenerate Python clients. Use `timeout_seconds` for HTTP calls,
  `RequestOptions` and binary upload `end()`. Append `_seconds` to the
  WebSocket options `request_timeout`, `retry_attempt_timeout`,
  `reconnect_initial_delay`, `reconnect_max_delay` and the transport source's
  `retry_delay` method. Read `duration_seconds` on middleware calls and outcomes.
- TypeScript middleware reports milliseconds in `durationMs` on both the
  call and its outcome. Rename `retryDelay` to `retryDelayMs`. Pass
  `end({ timeoutMs: null })` instead of `Infinity` to disable the upload
  deadline, or `end(timeout_seconds=None)` in Python. Use finite, nonnegative
  limits within the runtime's timer range.

#### Client errors

- Catch the same Python error class for an HTTP problem and its SSE
  equivalent, including `canon.problem` events. Use `error.status` for the
  HTTP response status. Embedded problems have no HTTP status.
- Treat malformed `application/problem+json` responses and contradictory
  codes or statuses as `ProtocolError` in both SDKs. Handle other non-problem HTTP
  failures with `HttpError`.

- Regenerate clients. Catch `ApiError` instead of `ClientError`, `WebSocketError`
  instead of `WebSocketClientError`, `WebRtcError` instead of `ViewerError` and
  `EventStreamParseError` instead of `StreamParseError`. Import these errors from
  the package root. Use `WebSocketStreamValidationError` in place of
  `WebSocketNotificationValidationError` in Python.
- Replace `WebSocketStreamClosed`, `WebSocketStreamFailed`, `WebSocketStreamRefused`
  and `WebSocketStreamsUnavailableError` with `WebSocketClosedError`,
  `WebSocketFailedError`, `WebSocketRefusedError` and `WebSocketOpenerError`.
  Catch `BinaryStreamTimeoutError` for upload timeouts in both languages
  (previously `TimeoutError` in Python and `WebSocketStreamTimeout` in TypeScript).
- Branch on the string `error.code`. Read numeric close codes from `close_code`
  or `closeCode`, including `closeCode` on WebRTC session results. Read timeout
  durations from `timeout_seconds` or `timeoutMs`. Use `numeric_code` or
  `numericCode` for JSON-RPC numbers. See [SDK errors](docs/06-codegen.md#errors-in-clients).

#### Example applications

- In the [reference service](examples/reference-service/README.md#test-the-task-api),
  set `DATABASE_URL` before importing `app.main`. For tests, replace
  `create_app(database=db, telemetry=options)` with `create_app(selected)`.
  Build `selected` with
  `composition.for_test(features=["tasks"], database=db, telemetry=options)`.
- In the Projects example, generate `python` and `web`. Import `ProjectsClient`
  and `ProblemError` from the shared package. Replace separate socket connections
  and `problemOf` with `createClient` and `problemFrom` in TypeScript.
- Regenerate Python WebSocket clients for the typed transport callbacks. In the calculator
  example, treat `CalcSession.call()` results as `float`.

### Added

- Inject `ServiceScope[T]` for a registered service class without declaring
  another provider. Use `async with services() as service:` to share one
  request scope across calls. Explicit scope providers still take precedence.
- Install `fastapi-canon[settings]` and inherit from
  [`fastapi_canon.integrations.settings.Settings`](docs/10-observability.md#protect-application-events)
  to register `SecretStr` and `SecretBytes` values automatically. Validation
  messages hide inputs by default.
- [Register settings secrets](docs/10-observability.md#protect-application-events)
  with `register_secrets(settings)` or pass an existing source to
  `Redaction(secret_source=loaded_secrets)`. Running loggers pick up new values.
- `McpRoutes` in `fastapi_canon.integrations.mcp` annotates `router.mcp`.

### Fixed

- `fastapi-canon explain` uses current API names and working guide links, for
  example `fastapi-canon explain canon.providers.E004` for WebRTC sessions.
- Sockets, binary streams and router-owned connections without `version=` use the
  [contract version](docs/integrations/websockets/01-methods-and-namespaces.md#contract-version)
  of `Composition(websocket=WebSocket(version=2))`. Regenerate clients whose version changes.

## 0.46.0 - 2026-12-25

### Breaking changes

Start with the [upgrade guide](docs/24-upgrading.md#upgrade-to-0460).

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
  [replacement table](docs/24-upgrading.md#move-websocket-operations-onto-routers).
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
  [viewer guide](docs/11-webrtc.md#watch-from-typescript).

### Added

- Declare MCP tools, resources and prompts on a router with
  [`@router.mcp.tool`, `resource` and `prompt`](docs/12-mcp.md#a-tool). They use
  the router's namespace, [gates](docs/12-mcp.md#authentication) and errors.
- `Mcp(session_state_store=...)` shares `UserSession` state between replicas.
- `check composition` no longer reports mounted `FastMCP` servers as `skipped`.

### Changed

- `canon.mcp.W001` is reported only when a feature mounts an MCP server.

## 0.45.0 - 2026-12-24

### Breaking changes

Start with the [upgrade guide](docs/24-upgrading.md#upgrade-to-0450).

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
- Replace what a gate returns with `composition.override(signed_in.returning(user))`.
- Read a message stream in tests with
  [`WebSocketTestClient.stream()`](docs/integrations/websockets/13-deployment-and-testing.md#test-the-application).
- Wrap a test in `async with running(app) as services:` from `fastapi_canon.testing`
  to [run the app and resolve its services](docs/14-testing.md).
  `services.request(identity)` opens a REQUEST scope with the values of your gates.
- `fastapi-canon db revision --rev-id` and `AlembicMigrations.revision(rev_id=...)`
  set the revision id.
- `AlembicMigrations(metadata=...)` works together with feature tables as the full
  migration schema, so columns the models no longer declare
  [stay in place](docs/09-database.md#keep-retired-columns). It may only add to them.
- `installed_database(app)`, its `InstalledDatabase` type and `run_migrations()` in
  `fastapi_canon.integrations.database`
  [test and run migrations](docs/09-database.md#migrations) from Python.
- Declare `Header()`, `Cookie()` and `Query()` parameters directly on gates.
- Pass `raises=` to `@authenticated` to document and map failures besides the 401.
- Pass query inputs to binary streams and sockets in generated clients.
- `TextSocket` and `BinarySocket` type the messages of an
  [untyped socket](docs/integrations/websockets/05-sockets.md#accept-one-message-type)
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
  [several services](docs/06-codegen.md#several-services-in-one-repository). Python
  app SDKs of different configurations can share an output directory.
- `signaling_peer` drives a `@webrtc` endpoint from Python, for
  [relays and tests](docs/11-webrtc.md#relay-and-test-from-python).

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
  [`Router(dependencies=...)`](docs/integrations/websockets/01-methods-and-namespaces.md#capacity-across-connections)
  for setup and cleanup. Router dependencies run before the gates of a mount, so move
  those gates to `requires=` on the router.
- Namespaces passed in `namespaces=` now inherit the
  [errors](docs/integrations/websockets/07-errors.md#share-errors) in the socket's
  `raises=`. Regenerate contracts and clients, and handle the added error codes.
- Remove `drain=` from sockets and mounts. Inject the application's drain with
  [`Inject[Drain]`](docs/integrations/websockets/03-connections-and-lifecycle.md#draining-connections)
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
  `/{id}`. See [WebSocket migration](docs/24-upgrading.md#websocket-connections).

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

- Set `expires_at=` on [`@authenticated`](docs/integrations/websockets/03-connections-and-lifecycle.md#authentication-and-credential-expiry)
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
  [`connection="dedicated"`](docs/integrations/websockets/01-methods-and-namespaces.md#session-connections)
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
