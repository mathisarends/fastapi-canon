# 21. Public API

Import from these paths only. Every other module is internal.

## Import paths

### Application

[Features](05-composition.md#features) · [gates](15-authentication.md) ·
[test gates](14-testing.md)

```python
from fastapi_canon import Bundle, Composition, Feature
from fastapi_canon import Gate, Inject, authenticated, gate
```

[Routers](20-routers.md)

```python
from fastapi_canon import (
    APIRouteKwargs,
    IncludeRouterKwargs,
    RouteKwargs,
    Router,
    RouterKwargs,
    SocketRouteKwargs,
    StreamRouteKwargs,
    WebSocket,
    WebSocketKwargs,
)
```

[Errors](02-errors.md) · [streaming](03-streaming.md) · [uploads](08-file-transfers.md)

```python
from fastapi_canon import (
    BinaryBody,
    CanonResponse,
    Error,
    ErrorOptions,
    ResponseHeaders,
)
from fastapi_canon.error import AnyError, ErrorCatalog, Problem, installed_catalog
```

[Scopes](09-database.md) · [jobs](13-background.md) · [service name](16-logging.md)

```python
from fastapi_canon import Background, BackgroundOptions, Scoped, Service, ServiceScope
```

[Tests](14-testing.md)

```python
from fastapi_canon.testing import Services, running
```

[Exceptions](#canon-exceptions)

```python
from fastapi_canon.errors import (
    CanonError,
    CanonStateError,
    ConfigurationError,
    ContainerUnavailableError,
    ErrorConfigurationError,
    FeatureConfigurationError,
    MissingDependencyError,
    ResponseConfigurationError,
)
```

### Contracts and checks

[Contract export](22-contracts.md) · [compatibility](25-compatibility.md)

```python
from fastapi_canon import __version__, export_contracts
from fastapi_canon.codegen.generators import Generator, Rendering, TargetConfig
from fastapi_canon.contracts import ContractSelection, Contracts
```

[Checks and inspection](23-checks-and-diagnostics.md)

```python
from fastapi_canon import check_app, inspect_app
from fastapi_canon.diagnostics import (
    CheckContext,
    CheckIssue,
    CheckReport,
    CheckResult,
    CompositionInfo,
    DependencyInfo,
    ErrorInfo,
    FeatureCheck,
    FeatureInfo,
    McpEndpointInfo,
    McpKind,
    McpOperationInfo,
    OperationInfo,
    OperationLookupError,
    WebSocketInfo,
    qualified_name,
)
```

### WebSockets

[Raw messages](04-websockets.md) ·
[connections](websockets/03-connections-and-lifecycle.md) ·
[binary streams](websockets/04-binary-streams.md) ·
[sockets](websockets/05-sockets.md) ·
[middleware](websockets/09-observability.md) ·
[route helpers](07-error-checking.md#transports)

```python
from fastapi_canon.websockets import (
    BinaryInput,
    BinaryOutput,
    BinarySocket,
    Connection,
    ConnectionClose,
    ConnectionOutcome,
    ConnectionScope,
    Disconnect,
    Drain,
    InputEnded,
    Limits,
    Middleware,
    RequestOutcome,
    RequestScope,
    Socket,
    SocketMessage,
    SocketProtocol,
    StreamOutcome,
    StreamScope,
    TextSocket,
    WebSocketRoutes,
)
```

[WebSocket tests](websockets/13-deployment-and-testing.md)

```python
from fastapi_canon.websockets.testing import (
    CallFailed,
    HandshakeRejected,
    InMemoryClientSocket,
    InMemorySocket,
    InMemorySocketFactory,
    MessageStream,
    SocketClosed,
    SocketFaults,
    StreamCompleted,
    WebSocketTestClient,
)
```

[Protocol bindings](websockets/05-sockets.md#typed-protocol-clients)

```python
from fastapi_canon.websockets.codegen.bindings import (
    BindingContext,
    ProtocolBinding,
    SocketBinding,
)
```

### Integrations

[Database](09-database.md) · [migrations](17-database-migrations.md)

```python
from fastapi_canon.integrations.database import (
    AcquireTransactionLock,
    AlembicMigrations,
    Database,
    DatabaseStateError,
    InstalledDatabase,
    MigrationError,
    SchemaCleanupError,
    installed_database,
    run_alembic_environment,
    run_migrations,
)
```

[Logging and settings](16-logging.md)

```python
from fastapi_canon.integrations.settings import Settings
from fastapi_canon.logging import (
    Logging,
    Redaction,
    RequestLogging,
    UvicornConfig,
    register_secrets,
    uvicorn_config,
)
```

[Tracing](10-observability.md)

```python
from fastapi_canon.integrations.opentelemetry import (
    Instrumentation,
    ResourceInstrumentation,
    SdkFactory,
    SdkProviders,
    Telemetry,
    console,
    service_resource,
)
from fastapi_canon.integrations.opentelemetry.httpx import (
    HttpxClients,
    instrument_httpx,
)
from fastapi_canon.integrations.opentelemetry.sqlalchemy import (
    SqlAlchemyEngines,
    instrument_sqlalchemy,
)
```

[MCP](12-mcp.md) · [route helpers](07-error-checking.md#transports)

```python
from fastapi_canon.integrations.mcp import (
    DeclaredMcpError,
    Mcp,
    McpMount,
    McpRoutes,
    McpScope,
)
```

[WebRTC](11-webrtc.md)

```python
from fastapi_canon.integrations.webrtc import (
    Answer,
    ConnectionState,
    IceCandidate,
    IceComplete,
    IceServer,
    Offer,
    Peer,
    PeerEvent,
    SignalingPeer,
    WebRTC,
    signaling_peer,
)
```

[Your own](#custom-integrations)

```python
from fastapi_canon.integration import (
    ContractExporter,
    Installer,
    Integration,
    IntegrationContext,
    IntegrationError,
    IntegrationPart,
    IntegrationRoute,
    ProviderContext,
    RouteContext,
    attach_route,
)
```

## Package and dependencies

```console
uv add "fastapi-canon[postgres,migrations,otel]~=0.47.0"
```

| Extra | Adds |
| --- | --- |
| none | HTTP, SSE, WebSockets and structlog |
| `codegen` | Client generation |
| `uploads` | Multipart forms |
| `settings` | Pydantic settings with log redaction |
| `sqlite`, `postgres`, `sqlmodel` | Database drivers and SQLModel sessions |
| `database` | SQLAlchemy without a driver |
| `migrations` | Alembic |
| `otel`, `otel-httpx`, `otel-sqlalchemy` | OpenTelemetry |
| `mcp`, `mcp-tasks` | MCP and background tools |

## Canon exceptions

```python
from fastapi_canon.errors import ConfigurationError, MissingDependencyError

try:
    app = composition.build(app)
except MissingDependencyError as exc:
    raise SystemExit(f"Install the required extra. {exc}") from exc
except ConfigurationError as exc:
    raise SystemExit(f"Check application settings. {exc}") from exc
```

| Exception | Raised for |
| --- | --- |
| `CanonError` | Any Canon failure |
| `ConfigurationError` | Invalid declarations and settings. Base of the next three. |
| `ErrorConfigurationError` | An `Error` or its catalog |
| `ResponseConfigurationError` | A `CanonResponse` |
| `FeatureConfigurationError` | Feature assembly |
| `MissingDependencyError` | A missing extra. Also a `ModuleNotFoundError`. |
| `CanonStateError` | Runtime state |
| `ContainerUnavailableError` | `Inject[T]` without a container |

## Custom integrations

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

- Features contribute each `IntegrationPart` through `Feature(integrations=[part])`.
  Read them from the `ProviderContext`.
- Set `auto_enable: ClassVar[bool] = True` to start when a feature contributes a part.
- Return an `Installer` from `prepare()`, which takes an `IntegrationContext`. Raise
  `IntegrationError` for invalid settings.
- For routes, call `attach_route(endpoint, route)` with an `IntegrationRoute`. Implement
  `check_route(route, context)` with a `RouteContext` and set a `ContractExporter` as
  `route.contract`.

## Commands and generated artifacts

```console
fastapi-canon inspect --app module:app
fastapi-canon check composition --composition module:composition
fastapi-canon check errors src
fastapi-canon explain CAN003
fastapi-canon contracts export --output-dir contracts
fastapi-canon generate
fastapi-canon db tables
fastapi-canon skill install
```
