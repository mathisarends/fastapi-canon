# Migrate WebSocket applications to Canon

To replace `router.include_channel` and `router.include_channels`, follow
[WebSocket endpoints](../../24-upgrading.md#websocket-endpoints).

For `WebSocketChannel`, explicit message streams and `@router.stream(path)`,
follow the [0.37.0 channel migration](../../24-upgrading.md#websocket-channels).
For declaring endpoints on `APIRouter`, follow the
[0.29.0 upgrade](../../24-upgrading.md#upgrade-to-0290).
The sections below describe earlier migrations.

## Canon 0.13.0 server composition

Replace the separate service, adapter factory and mounting objects with one router.
Rename `RpcRouter` to `CanonWebSocketRouter` and `Telemetry.rpc_middleware()` to
`Telemetry.websocket_middleware()`.

```python
from fastapi_canon.websockets.adapters.fastapi import CanonWebSocketRouter
from fastapi_canon.websockets.adapters.dishka import Dishka

rpc = CanonWebSocketRouter("/rpc", channels=[tasks], resolver=Dishka())
feature = Feature(name="tasks", routers=[rpc], providers=[TaskProvider])
app = Composition(features=[feature]).build(FastAPI())
contract = rpc.contract(title="Tasks", base_url="wss://api.example.com", app=app)
```

For several endpoints, use the router's `socket()` and `stream()` methods. Set
limits, middleware, rejections and the connection context on the router.

`RpcService`, `RpcRoutes`, `create_router` and `dishka_router` are removed. In
tests, pass the router to `RpcTestClient`. The wire contract stays the same.

## Migrate from pyrpckit or fastapi-rpckit

| Before | After |
| --- | --- |
| distribution `pyrpckit` or `fastapi-rpckit` | `fastapi-canon` |
| Python import `rpckit` or `fastapi_rpckit` | `fastapi_canon.websockets` |
| CLI `rpckit` or `fastapi-rpckit` | `fastapi-canon websockets` |
| optional `[fastapi]` extra | FastAPI is required; remove the extra |
| logger `rpckit` | logger `fastapi_canon.websockets` |

Update imports in application code, codegen sources, monkeypatch targets and
configuration. There is no `rpckit` compatibility shim, but both distributions can
be installed during the migration.

The FastAPI classes live in the adapter module:

```python
from fastapi_canon.websockets.adapters.fastapi import (
    CanonWebSocketRouter,
    FastApiSocket,
    serve_websocket,
)
```

With `Composition`, Dishka resolves services from the application's container. See
the [workspace example](../../../examples/stack_service.py).

These names stay the same, so dashboards and deployed clients keep working:

- JSON-RPC envelopes, method names and binary framing
- OpenRPC `x-rpckit-*` extensions and the `.rpcgen` manifest
- `rpckit.*` OpenTelemetry metrics and attributes

Regenerate the clients with your existing `rpcgen.toml` and the renamed CLI, then
run `--check` and your consumer tests.

### From pyrpckit 0.8 or earlier

Also apply the predecessor's 0.9 to 0.11 changelog. `rpckit.fastapi` is now
`fastapi_canon.websockets.adapters.fastapi`, and `rpckit.dishka` is now
`fastapi_canon.websockets.adapters.dishka`. Observers, hooks and custom transports
need code changes.

The [parity report](../../95-rpc-parity.md) records which applications were checked.

[Back to documentation](../../04-websockets.md)
