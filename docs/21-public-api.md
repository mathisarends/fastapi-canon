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

Use these import paths in applications. Other implementation modules are internal,
even when their names have no leading underscore.

```python
from fastapi_canon import Composition, Feature, Inject, Router, WebSocket
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry
from fastapi_canon.websockets import Socket
```

| Import from | Public names | Guide |
| --- | --- | --- |
| `fastapi_canon` | `Composition`, `Feature`, `Bundle` | [Assemble features](05-composition.md#features) |
| `fastapi_canon` | `Router`, `WebSocket`, `RouterKwargs`, `RouteKwargs`, `APIRouteKwargs`, `IncludeRouterKwargs`, `SocketRouteKwargs`, `StreamRouteKwargs`, `WebSocketKwargs` | [Declare routes and type wrappers](20-routers.md) |
| `fastapi_canon` | `Inject`, `authenticated`, `gate`, `Gate` | [Require access](05-composition.md#access-gates), [Test a gate](14-testing.md) |
| `fastapi_canon` | `Error`, `ErrorOptions` | [Declare failures](02-errors.md) |
| `fastapi_canon` | `CanonResponse`, `ResponseHeaders` | [Stream a response](03-streaming.md) |
| `fastapi_canon` | `BinaryBody` | [Read an upload](08-file-transfers.md#streaming-uploads) |
| `fastapi_canon` | `Scoped`, `ServiceScope` | [Open short scopes](09-database.md#short-scopes-for-workers-and-streams) |
| `fastapi_canon` | `Background`, `BackgroundOptions` | [Run jobs](13-background.md) |
| `fastapi_canon` | `Service` | [Identify a deployment](10-observability.md#identify-a-deployment) |
| `fastapi_canon` | `check_app`, `inspect_app` | [Inspect the app](23-checks-and-diagnostics.md) |
| `fastapi_canon` | `export_contracts` | [Export contracts](22-contracts.md) |
| `fastapi_canon` | `__version__` | [Check the installed version](25-compatibility.md#package-versions) |
| `fastapi_canon.error` | `AnyError`, `ErrorCatalog`, `Problem`, `installed_catalog` | [Inspect a mapping](02-errors.md#inspect-a-mapping) |
| `fastapi_canon.errors` | `CanonError`, `ConfigurationError`, `ErrorConfigurationError`, `FeatureConfigurationError`, `ResponseConfigurationError`, `MissingDependencyError`, `CanonStateError`, `ContainerUnavailableError` | [Catch exceptions](#canon-exceptions) |
| `fastapi_canon.contracts` | `Contracts`, `ContractSelection` | [Select contracts](22-contracts.md) |
| `fastapi_canon.diagnostics` | `CheckReport`, `CheckResult`, `CheckIssue`, `CheckContext`, `FeatureCheck`, `qualified_name` | [Check features](23-checks-and-diagnostics.md#add-a-feature-check) |
| `fastapi_canon.diagnostics` | `CompositionInfo`, `FeatureInfo`, `OperationInfo`, `DependencyInfo`, `ErrorInfo`, `OperationLookupError`, `McpOperationInfo`, `McpKind`, `McpEndpointInfo`, `WebSocketInfo` | [Inspect operations](23-checks-and-diagnostics.md#inspect-the-installed-composition) |
| `fastapi_canon.testing` | `running`, `Services` | [Test an app](14-testing.md) |
| `fastapi_canon.logging` | `Logging`, `RequestLogging`, `Redaction`, `register_secrets`, `UvicornConfig`, `uvicorn_config` | [Log requests and redact secrets](10-observability.md) |
| `fastapi_canon.websockets` | `Connection`, `ConnectionClose`, `Limits`, `Drain` | [Configure connections](integrations/websockets/03-connections-and-lifecycle.md) |
| `fastapi_canon.websockets` | `Socket`, `SocketMessage`, `Disconnect` | [Receive messages](04-websockets.md) |
| `fastapi_canon.websockets` | `TextSocket`, `BinarySocket`, `SocketProtocol` | [Handle socket frames](integrations/websockets/05-sockets.md) |
| `fastapi_canon.websockets` | `BinaryInput`, `BinaryOutput`, `InputEnded` | [Stream bytes](integrations/websockets/04-binary-streams.md) |
| `fastapi_canon.websockets` | `Middleware`, `ConnectionScope`, `ConnectionOutcome`, `RequestScope`, `RequestOutcome`, `StreamScope`, `StreamOutcome` | [Observe WebSockets](integrations/websockets/09-observability.md) |
| `fastapi_canon.websockets` | `WebSocketRoutes` | [Type route helpers](07-error-checking.md#transports) |
| `fastapi_canon.websockets.testing` | `WebSocketTestClient`, `InMemorySocket`, `InMemoryClientSocket`, `InMemorySocketFactory`, `SocketFaults`, `MessageStream`, `CallFailed`, `HandshakeRejected`, `SocketClosed`, `StreamCompleted` | [Test WebSockets](integrations/websockets/13-deployment-and-testing.md) |
| `fastapi_canon.websockets.codegen.bindings` | `BindingContext`, `SocketBinding`, `ProtocolBinding` | [Bind a protocol](integrations/websockets/05-sockets.md) |
| `fastapi_canon.integrations.mcp` | `Mcp`, `McpMount`, `McpScope`, `DeclaredMcpError`, `McpRoutes` | [Expose MCP operations](12-mcp.md), [Type helpers](07-error-checking.md#transports) |
| `fastapi_canon.integrations.webrtc` | `WebRTC`, `IceServer`, `Peer`, `PeerEvent`, `SignalingPeer`, `signaling_peer`, `Offer`, `Answer`, `IceCandidate`, `IceComplete`, `ConnectionState` | [Set up signaling](11-webrtc.md) |
| `fastapi_canon.integrations.settings` | `Settings` | [Load secrets](10-observability.md#protect-application-events) |
| `fastapi_canon.integrations.database` | `Database`, `InstalledDatabase`, `installed_database`, `AcquireTransactionLock`, `AlembicMigrations`, `run_migrations`, `run_alembic_environment`, `DatabaseStateError`, `MigrationError`, `SchemaCleanupError` | [Manage transactions and migrations](09-database.md) |
| `fastapi_canon.integrations.opentelemetry` | `Telemetry`, `Instrumentation`, `ResourceInstrumentation`, `SdkProviders`, `SdkFactory`, `console`, `service_resource` | [Trace requests](10-observability.md#tracing) |
| `fastapi_canon.integrations.opentelemetry.httpx` | `HttpxClients`, `instrument_httpx` | [Trace clients](10-observability.md#trace-outbound-requests-and-queries) |
| `fastapi_canon.integrations.opentelemetry.sqlalchemy` | `SqlAlchemyEngines`, `instrument_sqlalchemy` | [Trace engines](10-observability.md#trace-outbound-requests-and-queries) |
| `fastapi_canon.integration` | `Integration`, `IntegrationPart`, `ProviderContext`, `IntegrationContext`, `Installer`, `IntegrationError`, `IntegrationRoute`, `RouteContext`, `ContractExporter`, `attach_route` | [Add an integration](#custom-integrations) |
| `fastapi_canon.codegen.generators` | `Generator`, `TargetConfig`, `Rendering` | [Register a generator](22-contracts.md#client-generation) |

Use [`Composition.run()` or `Composition.container()`](05-composition.md#outside-the-app)
for commands and [`Logging.activate()`](10-observability.md#workers-and-commands)
for standalone logging. Only `None` selects a default. Explicit empty values such
as `message=""` keep their meaning.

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
Catch `CanonStateError` for runtime state failures or `ContainerUnavailableError`
when injected services lack a container.

## Custom integrations

Register an `Integration` on `Composition`. Pass each `IntegrationPart` on
`Feature` through [`integrations=`](05-composition.md#integrations).
Use `ProviderContext` to read contributed parts and bind services.

```python
from dataclasses import dataclass

from dishka import Provider, Scope
from fastapi_canon import Composition
from fastapi_canon.integration import Integration, ProviderContext


@dataclass(frozen=True)
class AuditLog:
    source: str


class Audit(Integration):
    def providers(self, context: ProviderContext) -> tuple[Provider, ...]:
        source = context.service.name if context.service else "local"
        provider = Provider()
        provider.provide(lambda: AuditLog(source), provides=AuditLog, scope=Scope.APP)
        return (provider,)


composition = Composition(service="tasks", integrations=[Audit()])
```

- Set `auto_enable: ClassVar[bool] = True` for a no-argument integration
  that should start when a feature contributes a part.
- In `prepare()`, read `IntegrationContext` and return an `Installer`.
  Raise `IntegrationError` with a code, message and hint for invalid settings.
- For routes, inherit `context.root_router` prefixes and dependencies.
  Call `attach_route(endpoint, route)` with an `IntegrationRoute`, check it
  with `check_route(route, context)` using `RouteContext` and supply a
  `ContractExporter` through `route.contract` for contract export.

## Commands and generated artifacts

| Command | Responsibility |
| --- | --- |
| `fastapi-canon inspect --app module:app` | Show the installed composition |
| `fastapi-canon check composition --composition module:composition` | Check a composition. Use `--app` for an installed app. |
| `fastapi-canon check errors src` | Analyze declared errors without importing the app |
| `fastapi-canon explain CAN003` | Explain a diagnostic |
| `fastapi-canon contracts export --output-dir contracts` | Export registered application contracts |
| `fastapi-canon db tables` | Inspect table ownership or manage migrations |
| `fastapi-canon skill install` | Install the project skill |
| `fastapi-canon generate` | Generate Python and TypeScript SDKs or run external targets |

See [client generation](06-codegen.md) for configuration, drift checks and
offline generation.
