# 21. Public API

Canon is one `fastapi-canon` distribution and one `fastapi_canon` import package.
Integrations share its version; extras select optional dependencies.
The base install includes HTTP,
SSE, WebSockets and structlog. Core imports and CLI help work
without codegen dependencies or telemetry runtimes.

These docs follow the checkout. See [releases](93-releases.md#current-versions) for
published and prepared versions and [compatibility](25-compatibility.md) for tested
scope.

## Package and dependencies

| Extra | Purpose |
| --- | --- |
| `settings` | Load Pydantic settings and register secrets for log redaction |
| `uploads` | Multipart parser for single/multiple HTTP file uploads and form fields |
| `otel` | Native FastAPI telemetry, observed Dishka ports and WebSocket middleware |
| `otel-httpx`, `otel-sqlalchemy` | Automatic Dishka resource telemetry and explicit per-client/per-engine adapters |
| `codegen` | Jinja2 templates and JSON Schema validation for generators |
| `database` | Async SQLAlchemy engine and session ownership, without a driver |
| `sqlite`, `postgres` | Database integration with aiosqlite or asyncpg |
| `sqlmodel` | SQLModel sessions on the same database integration |
| `mcp` | Expose tools, resources and prompts through FastMCP |
| `mcp-tasks` | Run MCP tools as background tasks |
| `migrations` | Alembic revision generation, upgrades and schema checks |

## Public namespaces

| Responsibility | Public imports | Guide |
| --- | --- | --- |
| Application routers and WebSocket connections | `fastapi_canon.Router`, `fastapi_canon.WebSocket` | [One feature router](20-routers.md) |
| Application composition and Dishka lifecycle | `fastapi_canon.Composition`, `Feature`, `Bundle` | [Composition](05-composition.md#features) |
| Scripts and CLI commands | `Composition.run()`, `Composition.container()` | [Outside the app](05-composition.md#outside-the-app) |
| Tests of a running app | `fastapi_canon.testing.running`, `Services` | [Testing](14-testing.md) |
| Background handlers and shutdown | `fastapi_canon.Background`, `BackgroundOptions` | [Background](13-background.md) |
| Service identity and structured logging | `fastapi_canon.Service`, `fastapi_canon.logging.Logging`, `Logging.activate()`, `RequestLogging`, `Redaction`, `register_secrets`, `uvicorn_config` | [Observability](10-observability.md#structured-logging) |
| Service settings | `fastapi_canon.integrations.settings.Settings` | [Protect application events](10-observability.md#protect-application-events) |
| Injected services and gate values | `fastapi_canon.Inject` | [Dependency injection](integrations/websockets/06-dependency-injection.md) |
| Composition checks and installed descriptions | `Composition.check(app)`, `fastapi_canon.check_app(app)`, `fastapi_canon.inspect_app(app)`; values `fastapi_canon.diagnostics.CheckReport`, `CheckIssue`, `CheckContext`, `CompositionInfo`, `FeatureInfo`, `OperationInfo`, `McpOperationInfo`, `WebSocketInfo`, `McpEndpointInfo` | [System checks](23-checks-and-diagnostics.md) |
| Database ownership, feature tables, migrations and locks | `fastapi_canon.integrations.database.Database`, `AlembicMigrations`, `AcquireTransactionLock`, `installed_database`, `InstalledDatabase`, `run_migrations` | [Databases](09-database.md) |
| Short service scopes | `fastapi_canon.Scoped`, `ServiceScope` | [Databases](09-database.md) |
| Access gates and authentication | `fastapi_canon.authenticated`, `gate`, `Gate` | [Access gates](05-composition.md#access-gates) |
| HTTP routes and contracts | `fastapi_canon.Router`, `Error`, `ErrorOptions`, `CanonResponse` | [Errors](02-errors.md) |
| Installed errors and Problem Details | `fastapi_canon.error.installed_catalog`, `ErrorCatalog`, `AnyError`, `Problem` | [Inspect a mapping](02-errors.md#inspect-a-mapping) |
| Streaming HTTP request bodies | `fastapi_canon.BinaryBody` | [File uploads](08-file-transfers.md#streaming-uploads) |
| Raw SSE response | `fastapi_canon.CanonResponse.sse()`, `ResponseHeaders` | [Streaming](03-streaming.md#describe-an-existing-raw-sse-response) |
| Typed SSE | `Router.get(..., response_class=EventSourceResponse)` | [Streaming](03-streaming.md) |
| WebSocket methods and message streams | `@router.ws.method()`, `@router.ws.stream()`; `fastapi_canon.websockets.WebSocketRoutes` for annotations | [WebSockets](04-websockets.md) |
| WebSocket connections | `Router(websocket=WebSocket(...))`, `Composition(websocket=WebSocket(...))` with `fastapi_canon.WebSocket` | [Connections](04-websockets.md#a-connection-for-one-router) |
| Typed or raw WebSocket messages and binary streams | `@router.socket(path)`, `@router.stream(path)`; `Socket` | [Sockets](integrations/websockets/05-sockets.md), [binary streams](integrations/websockets/04-binary-streams.md) |
| Socket reads | `SocketMessage`, `Disconnect` and `InputEnded` from `fastapi_canon.websockets` | [Socket reads](04-websockets.md#read-a-single-raw-message), [binary input](integrations/websockets/04-binary-streams.md#receive-and-send-frames) |
| Socket test clients | `fastapi_canon.websockets.testing.WebSocketTestClient`, `CallFailed`, `HandshakeRejected`, `InMemoryClientSocket`, `InMemorySocket`, `InMemorySocketFactory`, `MessageStream`, `SocketClosed`, `SocketFaults`, `StreamCompleted` | [Test the application](integrations/websockets/13-deployment-and-testing.md#test-the-application) |
| Socket bindings | `fastapi_canon.websockets.codegen.bindings.BindingContext`, `ProtocolBinding`, `SocketBinding` | [Protocol clients](integrations/websockets/05-sockets.md#typed-protocol-clients) |
| Router wrappers | `RouterKwargs`, `RouteKwargs`, `APIRouteKwargs`, `IncludeRouterKwargs` from `fastapi_canon` | [Typed HTTP options](20-routers.md#typed-http-options) |
| Shared connection settings | `fastapi_canon.WebSocketKwargs` | [Connection options](20-routers.md#share-websocket-connection-options) |
| WebRTC signaling | `@router.webrtc(path)` with `Peer`, `WebRTC`, `IceServer`, `PeerEvent`, `Offer`, `Answer`, `IceCandidate`, `IceComplete`, `ConnectionState`, `SignalingPeer` and `signaling_peer` from `fastapi_canon.integrations.webrtc` | [WebRTC](11-webrtc.md) |
| Contract export | `fastapi_canon.export_contracts`; `fastapi_canon.contracts.Contracts`, `ContractSelection`; `fastapi-canon contracts export` | [Application export](22-contracts.md) |
| Canon errors | `fastapi_canon.errors.CanonError` | [Canon exceptions](#canon-exceptions) |
| Telemetry declarations | `fastapi_canon.integrations.opentelemetry.Telemetry`, `Instrumentation`, `ResourceInstrumentation`, `SdkProviders`, `SdkFactory`, `console`, `service_resource` | [Telemetry](10-observability.md) |
| HTTP client and engine instrumentation | `HttpxClients`, `instrument_httpx` in `.opentelemetry.httpx`; `SqlAlchemyEngines`, `instrument_sqlalchemy` in `.opentelemetry.sqlalchemy` | [Resources](10-observability.md#trace-outbound-requests-and-queries) |
| MCP operations and mounted servers | `router.mcp`, `fastapi_canon.integrations.mcp.McpRoutes` for annotations, `Mcp`, `McpMount`, `McpScope`, `DeclaredMcpError` | [MCP](12-mcp.md) |
| Integration settings | `tables=`, `instrumentation=`, `mcp_mounts=` on `Feature`; `database=`, `telemetry=`, `mcp=`, `webrtc=` on `Composition` | [Integrations](05-composition.md#integrations) |
| Custom integrations | `fastapi_canon.integration.Integration`, `IntegrationPart`, `IntegrationContext`, `Installer`, `IntegrationError`, `IntegrationRoute`, `RouteContext`, `ContractExporter`, `attach_route` | [Custom integrations](#custom-integrations) |
| Generator extensions | `fastapi_canon.codegen.generators.Generator`, `TargetConfig`, `Rendering` | [Generator registration](22-contracts.md#client-generation) |

Import application-building names from `fastapi_canon`, specialized socket types
from `fastapi_canon.websockets` and optional types from their integration facade. Other implementation modules are internal, even without
a leading underscore, and may change in any release. Run the source checker with
`python -m fastapi_canon check errors`; see
[error checking](07-error-checking.md).

```python
from fastapi_canon import Composition, Feature, Inject, Router, WebSocket
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry
from fastapi_canon.websockets import Socket
```

Composition owns the application Dishka container and feature installation.
Applications own authentication, business resources and telemetry providers.
See [composition](05-composition.md) and the integration guides for lifecycle rules.

Only `None` selects a default. Explicit empty values such as `message=""`
keep their meaning.

## Canon exceptions

Import `CanonError` from `fastapi_canon.errors` to catch Canon failures.
Catch `ConfigurationError` for invalid declarations and startup settings.

```python
from fastapi_canon.errors import ConfigurationError, MissingDependencyError

try:
    app = composition.build(app)
except MissingDependencyError as exc:
    raise SystemExit(f"Install the required extra. {exc}") from exc
except ConfigurationError as exc:
    raise SystemExit(f"Check application settings. {exc}") from exc
```

For a narrower check, catch `ErrorConfigurationError` for an `Error` or its
catalog, `ResponseConfigurationError` for a response, or
`FeatureConfigurationError` for feature assembly. Protocol definitions and
integration settings also raise subclasses of `ConfigurationError`.
`MissingDependencyError` also inherits from `ModuleNotFoundError`.

## Custom integrations

Register your own `Integration` with
[`integrations=`](05-composition.md#integrations) on `Feature` and `Composition`.

- If the subclass takes no arguments, set `auto_enable: ClassVar[bool] = True`
  to let Canon create one shared instance when a feature needs it. Explicit
  configuration takes precedence.
- If it adds routes, apply the `prefix` and `dependencies` of
  `context.root_router` to keep the shared gates.

## Commands and generated artifacts

| Command | Responsibility |
| --- | --- |
| `fastapi-canon inspect --app module:app` | Show the installed composition |
| `fastapi-canon check composition --composition module:composition` | Preflight a composition. Use `--app` to check an installed app. |
| `fastapi-canon check errors src` | Analyze declared errors without importing the app |
| `fastapi-canon explain CAN003` | Explain a diagnostic |
| `fastapi-canon contracts export --output-dir contracts` | Export registered application contracts |
| `fastapi-canon db tables` | Inspect table ownership or manage migrations |
| `fastapi-canon skill install` | Install the project skill |
| `fastapi-canon generate` | Generate Python and TypeScript SDKs or run external targets |

See [client generation](06-codegen.md) for configuration, drift checks and
offline generation.
