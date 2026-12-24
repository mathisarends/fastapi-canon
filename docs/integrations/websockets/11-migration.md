# Migrate WebSocket applications to Canon

## Move operations onto routers

| Previous | Replacement |
| --- | --- |
| `tasks = WebSocketNamespace("tasks")`, `@tasks.method()` | `tasks = Router(namespace="tasks")`, `@tasks.ws.method()` |
| `WebSocket("/ws", namespaces=[...])` in `Feature(sockets=[socket])` | Remove both. Routers share `/ws`. |
| Settings or another path on that socket | [`Composition(websocket=WebSocket(...))`](../../04-websockets.md#one-connection-for-the-application) |
| `router.include_websocket(socket)` | [`Router(websocket=WebSocket(path))`](../../20-routers.md#give-a-router-its-own-websocket) |
| `tasks.namespace("admin")` | `Router(namespace="tasks.admin")`, included in `tasks` |
| `connection="dedicated"` on the namespace | `connection="dedicated"` on the router's `WebSocket` |
| Two sockets on one router | One router per connection |

## Replace RPC names

Regenerate your contracts and clients, then update your code. JSON-RPC messages,
method names and close codes stay the same.

```console
fastapi-canon generate --config fastapi-canon.toml
```

In generated clients, replace the `Rpc` prefix with `WebSocket`. For example,
`RpcClientError` becomes `WebSocketClientError`. The other names:

| Previous | Replacement |
| --- | --- |
| `RpcTransport` | `ClientTransport` |
| `error.rpc_code`, `rpcCode` | `error.numeric_code`, `numericCode` |
| `rpc: { ... }` in `createClient()` | `websocket: { ... }` |
| `rpc_headers=` | `websocket_headers=` |
| `client.rpc.ping()` for methods without a namespace | `client.websocket.ping()` |
| `"rpc"` in `AuthContext.transport` | `"websocket"` |
| `my_sdk.rpc`, `runtime/rpc/` | `my_sdk.websocket`, `runtime/websocket/` |
| `"rpc:tasks.rename"` in `operation-names` | `"websocket:tasks.rename"` |

If generation now rejects a nested name `websocket`, rename the operation with
`operation-names`.

Update your tools:

| Previous | Replacement |
| --- | --- |
| `x-rpc-*` in OpenRPC | `x-canon-*` with the same suffix |
| `inspect --rpc`, `rpc_mounts` | `inspect --websockets`, `websocket_mounts` |
| `"transport": "rpc"` in error check reports | `"transport": "websocket"` |
| `rpc.method_dependencies:*` in composition checks | `websocket.method_dependencies:*` |
| `explain CANON-029-RPC-*` | `explain CANON-029-WEBSOCKET-*` |
| log event `rpc.request` | `websocket.request` |
| `canon.websocket.rpc.calls` | `canon.websocket.calls` |
| `canon.websocket.rpc.active`, `.duration` | `canon.websocket.calls.active`, `.duration` |
| span name `RPC` for unknown methods | `jsonrpc` |

## Update WebSocket namespaces and clients

1. Replace `WebSocketChannel(namespace="tasks")` with `Router(namespace="tasks")`
   and declare its operations with `@tasks.ws.method()` and `@tasks.ws.stream()`.
   Replace `ChannelOptions` with `WebSocketOptions`. Import both from `fastapi_canon`.
2. Replace `channels=` with `Feature(routers=[...])`. Replace `.child()` and
   `.include_channel()` with a router that carries the full name, such as
   `Router(namespace="group.tasks")`, and include it in its parent.
   See [namespaces](01-services.md#namespaces).
3. Re-export the contract. Update schema readers from `x-rpckit-*` and `x-rpc-*` to `x-canon-*`.
   For example, read `x-canon-sockets` even when `servers` is empty.
4. [Move the standalone configuration](../../24-upgrading.md#move-standalone-clients-to-generate)
   to `fastapi-canon.toml`, run `fastapi-canon generate` and commit the regenerated
   files. The generator replaces `.rpcgen/manifest.json` with
   `.canon-websockets-sdk.json` in each output directory.
5. Update [metrics and attributes](09-observability.md) from `rpckit.*` to
   `canon.websocket.*`. Set instrumentation scope filters to `fastapi_canon.websockets`.

## Replace the standalone server API

Declare operations on a `Router`, and build the app with `Composition`:

```python
from fastapi import FastAPI
from fastapi_canon import Composition, Feature, Router, export_contracts

tasks = Router(namespace="tasks")


@tasks.ws.method()
async def count() -> int:
    return 3


feature = Feature(name="tasks", routers=[tasks], providers=[TaskProvider])
app = Composition(features=[feature]).build(FastAPI())
contract = export_contracts(app).openrpc
```

Clients call `tasks.count` on `/ws`. Set another path with
[`websocket=`](01-services.md#connections).

This replaces `RpcRouter`, `CanonWebSocketRouter`, `RpcService`, `RpcRoutes`,
`create_router` and `dishka_router`. The
[upgrade guide](../../24-upgrading.md#update-websocket-applications) lists the
replacement for each option. In tests, pass the app to `WebSocketTestClient`.

## Migrate from pyrpckit or fastapi-rpckit

| Before | After |
| --- | --- |
| distribution `pyrpckit` or `fastapi-rpckit` | `fastapi-canon` |
| Python import `rpckit` or `fastapi_rpckit` | `fastapi_canon.websockets` |
| CLI `rpckit` or `fastapi-rpckit` | `fastapi-canon generate` |
| optional `[fastapi]` extra | FastAPI is required; remove the extra |
| logger `rpckit` | logger `fastapi_canon.websockets` |

Update imports in application code, codegen sources, monkeypatch targets and
configuration. There is no `rpckit` compatibility shim, but both distributions can
be installed during the migration.

With `Composition`, Dishka resolves services from the application's container. See
the [workspace example](../../../examples/stack_service.py).

Keep JSON-RPC envelopes, method names and binary framing unchanged. Follow the
[namespace and client steps](#update-websocket-namespaces-and-clients) above.

### From pyrpckit 0.8 or earlier

Also apply the predecessor's 0.9 to 0.11 changelog. `Composition` replaces
`rpckit.fastapi` and `rpckit.dishka`. Observers, hooks and custom transports need code
changes.

The [parity report](../../95-websocket-parity.md) records which applications were checked.

[Back to documentation](../../04-websockets.md)
