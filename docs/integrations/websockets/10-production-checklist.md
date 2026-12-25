# Production checklist

Most protections are optional. Decide on each one before you deploy.

## Server

| Protection | Default | Change it with |
| --- | --- | --- |
| [Request deadline](01-methods-and-namespaces.md#request-deadlines) | Unlimited | `Limits(request_timeout_seconds=...)` or `timeout_seconds=` on a method |
| [Parallel calls per connection](03-connections-and-lifecycle.md#runtime-limits) | 32 | `Limits(max_concurrency=...)` |
| [Pending calls per connection](01-methods-and-namespaces.md#pending-work-per-connection) | 1024 | `Limits(max_pending_requests=...)` |
| [Message size](13-deployment-and-testing.md#message-size-and-transport-buffering) | 1 MiB | `Limits(max_message_bytes=...)` and your ASGI server |
| [Credential expiry](03-connections-and-lifecycle.md#authentication-and-credential-expiry) | None | `expires_at=` on `@authenticated` |
| [Graceful shutdown](13-deployment-and-testing.md#drain-before-stopping-an-asgi-server) | Closes at shutdown | `Inject[Drain]` before the server stops |
| [Remote baggage](09-observability.md#baggage) | Off | `Telemetry().websocket_middleware(propagate_baggage=True)` |

Limits apply to one connection. See
[capacity across connections](01-methods-and-namespaces.md#capacity-across-connections) for a
limit per worker.

## Generated clients

| Protection | Default | Change it with |
| --- | --- | --- |
| Call timeout | 30 seconds | `request_timeout_seconds` / `requestTimeoutMs` |
| [Reconnect](08-clients.md#reconnect) | Off | `reconnect` |
| [Retry](08-clients.md#retry-calls) | Off | `retry_attempts` / `retryAttempts` |
| [Heartbeat](08-clients.md#keepalive) | 30 seconds, TypeScript only | `heartbeatIntervalMs` |
| Close after repeated timeouts | Off, TypeScript only | `consecutiveTimeoutLimit` |

Client behavior is part of the generated code. After upgrading Canon, regenerate
and deploy the clients too:

```bash
uv run fastapi-canon generate
```

## Test failures

`SocketFaults` and `InMemorySocketFactory` simulate lost connections, slow peers
and rejected handshakes. See
[in-memory testing](13-deployment-and-testing.md#in-memory-testing-and-directional-faults).

[Back to documentation](../../04-websockets.md)
