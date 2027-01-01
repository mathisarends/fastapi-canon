# Architecture

```text
fastapi_canon/          Library and public facades
  integrations/base.py Integration and feature contribution contracts
  composition/         Features, installation, checks and application lifecycle
  logging/             Internal logging, context and redaction
  integrations/logging/ Logging configuration, HTTP and WebSocket access records
  routing/             HTTP routing, transport composition and dependency injection
  contracts/           Application contract export
  diagnostics/         Immutable descriptions and check results
  cli/                 Command dispatch and application-loading adapters
  error/               Error values and HTTP/OpenAPI adapters
  sse/                 Typed HTTP event streams
  websockets/          JSON-RPC methods, message sockets and binary streams
  integrations/        Optional settings, database, MCP, WebRTC and telemetry support
  codegen/             Client generation workflow and shared emitters
  checks/              Static error-contract analysis
tests/                 Unit, integration, contract and TypeScript suites
  fixtures/            Shared support, snapshots and generated clients
reference-service/     Tasks API tested against installed wheels
docs/                  Task guides and contributor reference
scripts/               Development, artifact and release commands
```

[smelt.yml](../../smelt.yml) defines and enforces the dependency map.

## Dependency direction

| Layer | Rule |
| --- | --- |
| Values and responses | Standard library and Pydantic only |
| HTTP and OpenAPI adapters | Use values and the read-only `ErrorCatalog` |
| FastAPI internals | Read only in `dependency_graph.py` and `traversal.py` |
| Routing | Builds on HTTP adapters |
| Logging | Values and Pydantic. Optional structlog and OpenTelemetry. |
| Settings | Optional. Core imports work without Pydantic Settings. |
| Dishka internals | Read provider declarations, registries and wrapper metadata only in `integrations/dishka.py` |
| Composition | Owns installation, Dishka and lifecycle |
| Contracts | Export without starting the runtime |
| SSE and WebSockets | Independent of each other |
| Integrations | Extend composition, loaded lazily |
| Generation | Builds SDKs from exported contracts |
| CLI | Adapts commands to the layers above |
| Analysis | Standard library only, never imports the application |

Core imports and CLI help must work without structlog, generator or telemetry packages.

## Tests

```text
fastapi_canon/error/registry.py
tests/unit/error/test_registry.py          Isolated behavior
tests/integration/error/test_registry.py   Real collaborators
tests/contract/error/test_registry.py      Schemas that consumers see
tests/fixtures/                            Snapshots and generated clients
```

See [choose tests](development.md#choose-tests).
