# 96. API design

This page sets the design rules for the public API and lists what breaks them today.
Remove a table once its changes are merged and keep the rules.

## Rules

1. **One way per task.** Delete a second way. Do not document it as advanced.
2. **One declaration per fact.** `raises=` lists failures, `requires=` checks access and
   `Inject` supplies services. Canon derives what each transport sends.
3. **One type per concept.** `Error` describes a failure on every transport.
4. **Canon assembles.** Applications declare features, routers and sockets. They do not
   mount, serve or export by hand.
5. **Short names.** The import path names the package and the transport, so names carry
   no `Canon` or `Rpc` prefix.
6. **Small facades.** Export a name only when a guide shows it.

## One failure, one declaration

The same `Error` gives different handshake answers today, depending on where it is
declared:

| Declared on | Status 404 | Status 409 |
| --- | --- | --- |
| HTTP route or gate | Problem Details | Problem Details |
| `WebSocket(raises=)` | Problem Details | Problem Details |
| `WebSocket(rejects=)` | Plain text, title only | Fails at startup |
| Gate on a `WebSocket` or `@router.socket` | Plain text, title only | Fails at startup |
| `@router.socket(raises=)` | Plain text, title only | Fails at startup |

A handshake is an HTTP request, so it can carry every status. Accept any `Error` in
`raises=` and let the moment of failure choose the form:

| Failure | Client receives |
| --- | --- |
| Before acceptance | The status with Problem Details |
| RPC call or message stream | A JSON-RPC error with the problem |
| Socket or binary stream after acceptance | A close with `code` as the reason |

Close with 1013 for 429 and 503, with 1011 for other server errors and with 1008 for
other client errors. Use the same codes when the server cannot answer a handshake
with HTTP.

## Remove the second way

`Router` builds a `CanonWebSocketRouter` for each endpoint, copies its only route and
drops it. No example uses the class or its options.

| Remove | Use instead | Works today |
| --- | --- | --- |
| `CanonWebSocketRouter` | `Feature(sockets=...)`, `Router.include_websocket`, `@router.socket`, `@router.stream` | Yes |
| `rejects=`, `closes=`, `rejections=`, `error_mapper=` | `raises=` | Needs the rule above |
| `RpcErrorBinding`, `RpcError` subclasses | `Error`, with `extensions=` for typed fields | Yes |
| `RpcReject`, `RpcRejection` | Raise the domain exception | Needs the rule above |
| `before_accept=` | `dependencies=` with a `yield` dependency | Yes |
| `hooks=` | `Depends` in the `context=` function | Yes |
| `resolver=`, `resolver_scope=` | Dishka providers | Yes |
| `serve=` | `@router.socket` with `Inject[Socket]` | Yes |
| `router.contract()` | `export_contracts(app)` | Yes |
| `create_server()`, `RpcServer` | The test client with a composed app | Yes |
| `serve()`, `ServeOptions`, `Handshake`, `RpcWebSocket` | Internal, because FastAPI is required | Yes |
| `drain=` on every socket | One drain per `Composition`, read with `Inject[Drain]` | New work |

A connection limit then needs no middleware or custom router. Here `slots` is the
application's own counter:

```python
from collections.abc import AsyncIterator

from fastapi import Depends
from fastapi_canon import Error, WebSocket

at_capacity = Error(error=AtCapacity, status=503, code="at_capacity")


async def connection_slot() -> AsyncIterator[None]:
    slots.acquire()  # Raises AtCapacity.
    try:
        yield
    finally:
        slots.release()


tasks = WebSocket("/rpc", raises=[at_capacity], dependencies=[Depends(connection_slot)])
```

## What stays

`fastapi_canon.websockets` shrinks from 78 names to 18:

- Handlers: `Socket`, `SocketMessage`, `BinaryInput`, `BinaryOutput`, `Connection`,
  `ConnectionClose` and `ConnectionExpiry`.
- Settings: `SocketProtocol`, `MessageType`, `Limits` and `Drain`.
- Middleware: `Middleware`, `ConnectionScope`, `RequestScope`, `StreamScope` and the
  matching `ConnectionOutcome`, `RequestOutcome` and `StreamOutcome`.

Import `WebSocket` and `WebSocketNamespace` from `fastapi_canon` only. JSON-RPC stays
the wire format, but server code no longer names it.

## The rest of the repository

| Area | Second way | Change |
| --- | --- | --- |
| MCP | `fastapi_canon.integrations.mcp.Inject` is the root `Inject` | Remove the export |
| Client generation | `sse` and `websockets` commands with their own configuration beside `generate` | Keep `generate` and `contracts export`. Both formats stay available as targets. |
| Assembly | `ErrorRegistry` and `install_openapi_contracts` serve apps without `Composition` | Make them internal |
| SSE | `CanonStreamRouter` wraps every route like the WebSocket router | Register routes directly |
| Routing | `CanonRouter` keeps the prefix internally | Rename it |

## Open decisions

| Question | Recommendation |
| --- | --- |
| Do applications need `rpc_code`, the numeric JSON-RPC code? | No. Clients branch on `code`. `Error` always sends `-32000`. |
| Does a close send `code` instead of the title? | Yes. Canon already sends `credentials_expired`, and titles may change. |
| Must Canon support apps without `Composition`? | No. One way to assemble keeps gates, errors and scopes complete. |
| Does `CanonResponse` keep its prefix? | Yes. `Response` would hide FastAPI's class in the same modules. |

## Carry it out

Merge these steps before the next release, so applications migrate once:

1. Accept every `Error` in `raises=` and remove the other error options and types.
2. Remove `CanonWebSocketRouter` and the options that only it has. Move its tests to
   composed apps.
3. Give `Composition` the drain.
4. Shrink the facade and rename the remaining types.
5. Apply the table for the rest of the repository.

Add no aliases. List each step in the [upgrade guide](24-upgrading.md).
