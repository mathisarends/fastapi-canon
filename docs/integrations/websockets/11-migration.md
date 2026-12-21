# Migrate WebSocket applications to Canon

## Update WebSocket namespaces and clients

1. Declare each endpoint with `WebSocket`. Replace `WebSocketChannel(namespace="tasks")`
   with `WebSocketNamespace("tasks")` and `ChannelOptions` with `WebSocketOptions`.
   Import all three from `fastapi_canon`.
2. Change `channels=` and `.channels` to `namespaces=` and `.namespaces`, including
   on low-level routers. Replace `.child()` with `.namespace()` and
   `.include_channel()` with `.include_namespace()`. Read the group name from `.name`.
   See [reusable namespaces](01-services.md#namespaces).
3. Re-export the contract. Update schema readers from `x-rpckit-*` to `x-canon-*`.
   For example, read `x-canon-sockets` even when `servers` is empty.
4. Rename the standalone configuration to `canon.toml` and update CI paths.
   Run [client generation](08-clients.md#generate) and commit the regenerated
   files. The generator replaces `.rpcgen/manifest.json` with
   `.canon-websockets-sdk.json` in each output directory.
5. Update [metrics and attributes](09-observability.md) from `rpckit.*` to
   `canon.websocket.*`. Set instrumentation scope filters to `fastapi_canon.websockets`.

## Canon 0.13.0 server composition

Replace the separate service, adapter factory and mounting objects with one router.
Rename `RpcRouter` to `CanonWebSocketRouter` and `Telemetry.rpc_middleware()` to
`Telemetry.websocket_middleware()`.

```python
from fastapi_canon.websockets.adapters.fastapi import CanonWebSocketRouter
from fastapi_canon.websockets.adapters.dishka import Dishka

rpc = CanonWebSocketRouter("/rpc", namespaces=[tasks], resolver=Dishka())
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

Keep JSON-RPC envelopes, method names and binary framing unchanged. Follow the
[namespace and client steps](#update-websocket-namespaces-and-clients) above.

### From pyrpckit 0.8 or earlier

Also apply the predecessor's 0.9 to 0.11 changelog. `rpckit.fastapi` is now
`fastapi_canon.websockets.adapters.fastapi`, and `rpckit.dishka` is now
`fastapi_canon.websockets.adapters.dishka`. Observers, hooks and custom transports
need code changes.

The [parity report](../../95-rpc-parity.md) records which applications were checked.

[Back to documentation](../../04-websockets.md)
