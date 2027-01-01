# 21. Public API

Only the imports listed below are public.

## Import paths

### Application

[Features](05-composition.md#features) · [gates](15-authentication.md) ·
[test gates](14-testing.md)

```python
from fastapi_canon import Application, Feature
from fastapi_canon import ApiKeyHeader, Bearer, CookieAuth, ref
from fastapi_canon import Gate, Inject, authenticated, gate, permission, public
```

[Routers](20-routers.md)

```python
from fastapi_canon import Router, WebSocket
```

[Errors](02-errors.md) · [streaming](03-streaming.md) · [uploads](08-file-transfers.md)

```python
from fastapi_canon import (
    BinaryBody,
    CanonResponse,
    Error,
    ErrorOptions,
    Event,
    ResponseHeaders,
    Resumable,
    Resume,
)
```

[Scopes](09-database.md) · [background](13-background.md) · [service name](16-logging.md)

```python
from fastapi_canon import (
    Background,
    Lease,
    Lost,
    Scoped,
    Service,
    Shutdown,
    Worker,
)
```

[Contracts](22-contracts.md) · [checks](23-checks-and-diagnostics.md) ·
[version](#package-and-dependencies)

```python
from fastapi_canon import __version__, check_app, export_contracts, inspect_app
```

### Integrations

[Database](09-database.md) ·
[logging and settings](16-logging.md) · [tracing](10-observability.md) ·
[MCP](12-mcp.md) · [WebRTC](11-webrtc.md)

```python
from fastapi_canon.integrations.database import Database, Tables
from fastapi_canon.integrations.logging import (
    AccessLog,
    JobLogging,
    Logging,
    Redaction,
    RequestLogging,
)
from fastapi_canon.integrations.mcp import Mcp, McpMount
from fastapi_canon.integrations.opentelemetry import (
    Instrumentation,
    OperationSpans,
    Telemetry,
)
from fastapi_canon.integrations.settings import Settings
from fastapi_canon.integrations.webrtc import IceServer, Peer, WebRTC
```

### Testing

[App fixtures](14-testing.md) · [WebSocket tests](websockets/13-deployment-and-testing.md)

```python
from fastapi_canon.testing import (
    InMemorySocketFactory,
    Services,
    SocketFaults,
    WebSocketTestClient,
    running,
)
```

### Error handling

[Error mappings](02-errors.md)

```python
from fastapi_canon.error import (
    AnyError,
    Conflict,
    ErrorCatalog,
    ErrorDeclaration,
    Forbidden,
    InvalidArgument,
    NotFound,
    Problem,
    RateLimited,
    Unauthenticated,
    Unavailable,
    installed_catalog,
)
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

[Contract export](22-contracts.md)

```python
from fastapi_canon.codegen import Generator, Rendering, TargetConfig
from fastapi_canon.contracts import ContractSelection, Contracts
```

[Checks and inspection](23-checks-and-diagnostics.md)

```python
from fastapi_canon.diagnostics import (
    CheckIssue,
    CheckReport,
    CheckResult,
    CompositionInfo,
    DependencyInfo,
    ErrorInfo,
    FeatureInfo,
    McpEndpointInfo,
    McpKind,
    McpMountInfo,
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
    MessageStream,
    SocketClosed,
    StreamCompleted,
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

### Integration details

[Database](09-database.md)

```python
from fastapi_canon.integrations.database import (
    AcquireTransactionLock,
    DatabaseStateError,
    SchemaCleanupError,
)
```

[Logging and settings](16-logging.md)

```python
from fastapi_canon.integrations.logging import (
    UvicornConfig,
    log_context,
    register_secrets,
    uvicorn_config,
)
```

[Commands](#commands-and-generated-artifacts)

```python
from fastapi_canon.cli import main
```

[Tracing](10-observability.md)

```python
from fastapi_canon.integrations.opentelemetry import (
    ResourceInstrumentation,
    SdkFactory,
    SdkProviders,
    console,
    otlp,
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
from fastapi_canon.integrations.mcp import DeclaredMcpError, McpRoutes
```

[WebRTC](11-webrtc.md)

```python
from fastapi_canon.integrations.webrtc import (
    Answer,
    ConnectionState,
    Duplex,
    IceCandidate,
    IceComplete,
    Offer,
    PeerEvent,
    Receive,
    Send,
    SignalingPeer,
    signaling_peer,
)
```

[Your own](#custom-integrations)

```python
from fastapi_canon.integrations.base import (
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
uv add "fastapi-canon[postgres,otel]~=0.56.0"
```

[Package metadata](../pyproject.toml) lists the supported versions.

```python
print(__version__)
```

| Extra | Adds |
| --- | --- |
| none | HTTP, SSE, WebSockets and `AccessLog()` |
| `logging` | Structured logging with structlog |
| `codegen` | Client generation |
| `uploads` | Multipart forms |
| `server` | Uvicorn for `fastapi-canon serve` and workers with routers |
| `settings` | Pydantic settings with log redaction |
| `sqlite`, `postgres`, `sqlmodel` | Database drivers and SQLModel sessions |
| `database` | SQLAlchemy without a driver |
| `otel`, `otel-otlp`, `otel-httpx`, `otel-sqlalchemy` | OpenTelemetry |
| `mcp`, `mcp-tasks` | MCP and background tools |

## Canon exceptions

```python
from fastapi_canon.errors import ConfigurationError, MissingDependencyError

try:
    app = application.build(app)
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
from fastapi_canon import Application
from fastapi_canon.integrations.base import Integration, ProviderContext


@dataclass(frozen=True)
class AuditLog:
    source: str


class Audit(Integration):
    def providers(self, context: ProviderContext) -> tuple[Provider, ...]:
        source = context.service.name if context.service else "local"
        provider = Provider()
        provider.provide(lambda: AuditLog(source), provides=AuditLog, scope=Scope.APP)
        return (provider,)


application = Application(name="tasks", integrations=[Audit()])
```

- Read feature `IntegrationPart` instances from `ProviderContext`.
- Register each type once. Canon runs `providers()`, overrides, then
  `final_providers()`. Each phase follows list order. Lifespans close in reverse.
- Return an `Installer` from `prepare(context: IntegrationContext)`.
  Raise `IntegrationError` for invalid settings.
- For routes, call `attach_route(endpoint, route)` with an `IntegrationRoute`. Implement
  `check_route(route, context)` with a `RouteContext` and set a `ContractExporter` as
  `route.contract`.

## Commands and generated artifacts

```console
fastapi-canon serve --app module:app --port 8000
fastapi-canon worker --app module:worker
fastapi-canon inspect --app module:app
fastapi-canon rules
fastapi-canon check
fastapi-canon check --static
fastapi-canon check structure src --select ALL
fastapi-canon check composition --app module:app
fastapi-canon check errors src
fastapi-canon explain CAN003
fastapi-canon contracts export --output-dir contracts
fastapi-canon generate
fastapi-canon db tables
fastapi-canon skill install
```

| `serve` option | Effect |
| --- | --- |
| `--reload` | Restarts on project changes |
| `--ws-ping-interval 5`, `--ws-ping-timeout 5` | Seconds between WebSocket pings and for the pong |
| `--timeout-graceful-shutdown 35` | Seconds to wait for open connections on shutdown |

### Custom entry point

```python
from fastapi_canon.cli import main

raise SystemExit(main(["worker", "--app", "shop.runner:runner"]))
```
