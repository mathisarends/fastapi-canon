# Canon docs

Start with the [quickstart](01-quickstart.md) or
[upgrade an existing app](24-upgrading.md).

These guides describe the `main` branch. The [changelog](../CHANGELOG.md) lists what is
not released yet.

## Learn

| | Guide | You learn |
| --- | --- | --- |
| 1 | [Quickstart](01-quickstart.md) | HTTP, SSE and WebSockets with one error, plus generated clients |
| 2 | [Errors](02-errors.md) | Public errors, fields, headers and what clients receive |
| 3 | [Streaming](03-streaming.md) | Typed SSE, the check-before-you-stream rule, POST event streams |
| 4 | [WebSockets](04-websockets.md) | WebSocket calls and message streams |
| 5 | [Composition](05-composition.md) | Features, Dishka services and policies |
| 6 | [Client generation](06-codegen.md) | Python and TypeScript app SDKs, drift checks |
| 7 | [Error checking](07-error-checking.md) | Finding undeclared errors before runtime |

## Build for production

| | Guide | You learn |
| --- | --- | --- |
| 8 | [File transfers](08-file-transfers.md) | Uploads, streaming bodies and downloads |
| 9 | [Database](09-database.md) | Transactions, short scopes and migrations |
| 10 | [Observability](10-observability.md) | Tracing and request logs |
| 11 | [WebRTC](11-webrtc.md) | Signal a connection to an external peer |
| 12 | [MCP](12-mcp.md) | Tools for AI agents |
| 13 | [Background](13-background.md) | Events, periodic work and queues |
| 14 | [Testing](14-testing.md) | Running the app, signed-in users and replacements |

## Look up

| | Reference |
| --- | --- |
| 20 | [Routers](20-routers.md): every router and response option |
| 21 | [Public API](21-public-api.md): import paths |
| 22 | [Contract export](22-contracts.md): OpenAPI and OpenRPC documents |
| 23 | [Checks and diagnostics](23-checks-and-diagnostics.md): composition checks and codes |
| 24 | [Upgrading](24-upgrading.md): migration steps per release |
| 25 | [Compatibility](25-compatibility.md): tested dependency versions |
| 26 | [TypeScript client](26-typescript-client.md): credentials and HTTP |

Transport details live in [`integrations/`](integrations): SSE and WebSockets
deep dives, numbered in reading order. Runnable apps are in
[`examples/`](../examples/README.md).

## Work on Canon

[90 Contributing](90-contributing.md) · [91 Architecture](91-architecture.md) ·
[92 Guardrails](92-architecture-guardrails.md) · [93 Releases](93-releases.md) ·
[94 Repository migration](94-repository-migration.md) · [95 WebSocket parity](95-websocket-parity.md) ·
[96 API design](96-api-design.md)
