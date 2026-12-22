# Production checklist

Most protections are optional. Decide on each one before you deploy.

## Server

| Protection | Default | Change it with |
| --- | --- | --- |
| [Request deadline](01-services.md#request-deadlines) | Unlimited | `Limits(request_timeout_seconds=...)` or `timeout_seconds=` on a method |
| [Parallel calls per connection](03-connections-and-events.md#runtime-limits) | 32 | `Limits(max_concurrency=...)` |
| [Pending calls per connection](01-services.md#pending-work-per-connection) | 1024 | `Limits(max_pending_requests=...)` |
| [Message size](13-transports.md#message-size-and-transport-buffering) | 1 MiB | `Limits(max_message_bytes=...)` and your ASGI server |
| [Credential expiry](03-connections-and-events.md#authentication-and-credential-expiry) | None | `expires_at=` on `@authenticated` |
| [Graceful shutdown](13-transports.md#drain-before-stopping-an-asgi-server) | Closes at shutdown | `Inject[RpcDrain]` before the server stops |
| [Remote baggage](09-observability.md#baggage) | Off | `OpenTelemetry(propagate_baggage=True)` |

Limits apply to one connection. See
[capacity across connections](01-services.md#capacity-across-connections) for a
limit per worker.

## Generated clients

| Protection | Default | Change it with |
| --- | --- | --- |
| Call timeout | 30 seconds | `request_timeout` / `requestTimeoutMs` |
| [Reconnect](08-clients.md#reconnect) | Off | `reconnect` |
| [Retry](08-clients.md#retry-calls) | Off | `retry_attempts` / `retryAttempts` |
| [Heartbeat](08-clients.md#keepalive) | 30 seconds, TypeScript only | `heartbeatIntervalMs` |
| Close after repeated timeouts | Off, TypeScript only | `consecutiveTimeoutLimit` |

Client behavior is part of the generated code. After upgrading Canon, regenerate
and deploy the clients too:

```bash
uv run fastapi-canon websockets generate --config canon.toml
```

## Test failures

`SocketFaults` and `InMemorySocketFactory` simulate lost connections, slow peers
and rejected handshakes. See
[in-memory testing](13-transports.md#in-memory-testing-and-directional-faults).

[Back to documentation](../../04-websockets.md)
