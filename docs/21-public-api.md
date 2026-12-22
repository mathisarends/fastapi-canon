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
| `uploads` | Multipart parser for single/multiple HTTP file uploads and form fields |
| `otel` | Native FastAPI telemetry, observed Dishka ports and WebSocket middleware |
| `otel-httpx`, `otel-sqlalchemy` | Automatic Dishka resource telemetry and explicit per-client/per-engine adapters |
| `codegen` | Jinja2 templates and JSON Schema validation for generators |
| `database` | Async SQLAlchemy engine and session ownership, without a driver |
| `sqlite`, `postgres` | Database integration with aiosqlite or asyncpg |
| `sqlmodel` | SQLModel sessions on the same database integration |
| `migrations` | Alembic revision generation, upgrades and schema checks |

## Public namespaces

| Responsibility | Public imports | Guide |
| --- | --- | --- |
| Application routers and WebSocket endpoints | `fastapi_canon.Router`, `fastapi_canon.WebSocket` | [One feature router](20-routers.md) |
| Application composition and Dishka lifecycle | `fastapi_canon.Composition`, `Feature`, `Bundle` | [Composition](05-composition.md#features) |
| Scripts and CLI commands | `Composition.run()`, `Composition.container()` | [Outside the app](05-composition.md#outside-the-app) |
| Background handlers and shutdown | `fastapi_canon.Background`, `BackgroundOptions` | [Background](13-background.md) |
| Service identity and structured logging | `fastapi_canon.Service`, `fastapi_canon.logging.Logging`, `RequestLogging`, `Redaction`, `activate_logging`, `uvicorn_config` | [Observability](10-observability.md#structured-logging) |
| Typed transport dependencies and context hooks | `fastapi_canon.Inject` | [Dependency injection](integrations/websockets/06-dependencies.md) |
| Composition checks and installed HTTP descriptions | `Composition.check(app)`, `fastapi_canon.check_app(app)`, `fastapi_canon.inspect_app(app)`; values `fastapi_canon.diagnostics.CheckReport`, `CheckIssue`, `CheckContext`, `CompositionInfo`, `FeatureInfo`, `OperationInfo` | [System checks](23-checks-and-diagnostics.md) |
| Database ownership, feature tables, migrations and locks | `fastapi_canon.integrations.database.Database`, `AlembicMigrations`, `AcquireTransactionLock` | [Databases](09-database.md) |
| Short service scopes | `fastapi_canon.Scoped`, `ServiceScope` | [Databases](09-database.md) |
| Access gates and authentication | `fastapi_canon.authenticated`, `gate`, `Gate` | [Access gates](05-composition.md#access-gates) |
| HTTP routes and contracts | `fastapi_canon.Router`, `Error`, `ErrorOptions`, `CanonResponse`; `Problem`; `fastapi_canon.error.ErrorRegistry` for manual assembly without `Composition` | [HTTP contracts](02-errors.md) |
| Streaming HTTP request bodies | `fastapi_canon.BinaryBody` | [File uploads](08-file-transfers.md#streaming-uploads) |
| Typed SSE | `Router.get(..., response_class=EventSourceResponse)` | [SSE contracts](03-streaming.md) |
| WebSocket JSON-RPC | `Feature(routers=[socket])` or `Router.include_websocket(socket)` with `fastapi_canon.WebSocket` | [WebSockets](04-websockets.md) |
| Reusable WebSocket methods and streams | `fastapi_canon.WebSocketNamespace` | [Namespaces](integrations/websockets/01-services.md#namespaces) |
| Typed or raw WebSocket messages and binary streams | `@router.socket(path)`, `@router.stream(path)`; `Socket` | [Sockets](integrations/websockets/05-sockets.md), [binary streams](integrations/websockets/04-streams.md) |
| WebSocket mount settings | `fastapi_canon.WebSocketOptions` | [Connection options](20-routers.md#share-websocket-connection-options) |
| WebRTC signaling | `@webrtc`, `Peer`, `WebRTC` and `IceServer` from `fastapi_canon.integrations.webrtc` | [WebRTC](11-webrtc.md) |
| Contract export | `fastapi_canon.export_contracts`; `fastapi_canon.contracts.Contracts`, `ContractSelection`; `fastapi-canon contracts export` | [Application export](22-contracts.md) |
| OpenAPI contracts without `Composition` | `fastapi_canon.openapi.install_openapi_contracts`, `validate_openapi_contracts` | [Composition](05-composition.md) |
| Canon errors | `fastapi_canon.errors.CanonError`; `ConfigurationError` for startup failures | [Problems](02-errors.md) |
| Exception handlers and full-stack middleware | `fastapi_canon.ErrorHandler`, `OuterMiddleware` | [Errors](02-errors.md#custom-exception-handlers), [middleware](05-composition.md#middleware) |
| Telemetry declarations | `fastapi_canon.integrations.opentelemetry.Telemetry`, `Instrumentation`, `ResourceInstrumentation`, `SdkProviders`, `SdkFactory`, `console` | [Telemetry](10-observability.md) |
| HTTP client and engine instrumentation | `HttpxClients`, `instrument_httpx` in `.opentelemetry.httpx`; `SqlAlchemyEngines`, `instrument_sqlalchemy` in `.opentelemetry.sqlalchemy` | [Resources](10-observability.md#useful-options) |
| MCP features | `fastapi_canon.integrations.mcp.McpServer`, `McpMount`, `McpScope`, `Mcp`, `Inject`, `DeclaredToolError` | [MCP](12-mcp.md) |
| Integration settings | `AppIntegrations` and `FeatureIntegrations` from `fastapi_canon.integrations` | [Integrations](05-composition.md#integrations) |
| Custom integrations | `fastapi_canon.integration.Integration`, `IntegrationPart`, `IntegrationContext`, `Installer`, `IntegrationError`, `IntegrationRoute`, `RouteContext`, `ContractExporter`, `attach_route` | [Integrations](05-composition.md#integrations) |
| Generator extensions | `fastapi_canon.codegen.generators.Generator`, `TargetConfig`, `Rendering` | [Generator registration](22-contracts.md#client-generation) |

Import application-building names from `fastapi_canon`, specialized socket types
from `fastapi_canon.websockets` and optional types from their integration facade. Other implementation modules are internal, even without
a leading underscore, and may change in any release. Run the source checker with
`python -m fastapi_canon check errors`; see
[error checking](07-error-checking.md).

```python
from fastapi_canon import Composition, Feature, Inject, Router, WebSocket
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry
from fastapi_canon.websockets import Socket
```

Composition owns the application Dishka container and feature installation.
Applications own authentication, business resources and telemetry providers.
See [composition](05-composition.md) and the integration guides for lifecycle rules.

Only `None` selects a default. Explicit empty values such as `message=""`
keep their meaning.

## Commands and generated artifacts

| Command | Responsibility |
| --- | --- |
| `fastapi-canon contracts export` | Export registered application contracts |
| `fastapi-canon generate` | Generate Python and TypeScript app SDKs, standalone clients or external targets |
| `fastapi-canon sse` | Export and generate specialized stream clients |
| `fastapi-canon websockets` | Export OpenRPC and generate RPC/socket clients |

See [client generation](06-codegen.md) for configuration, drift checks and
offline generation.
