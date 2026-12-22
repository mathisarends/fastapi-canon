# 96. API design

This page sets the design rules for the public API and lists what still breaks them.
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

A handshake is an HTTP request, so it can carry every status. `raises=` accepts any
`Error`, and the moment of failure chooses the form:

| Failure | Client receives |
| --- | --- |
| Before acceptance | The status with Problem Details |
| RPC call or message stream | A JSON-RPC error with the problem |
| Socket or binary stream after acceptance | A close with `code` as the reason |

Clients branch on `code`. Titles and numeric JSON-RPC codes carry no decision.

## Remove the second way

`Composition` is the only way to assemble an application. It keeps gates, errors and
scopes complete.

| Remove | Use instead |
| --- | --- |
| `drain=` on every socket | One drain per `Composition`, read with `Inject[Drain]` |

## What stays

`fastapi_canon.websockets` shrinks to 18 names:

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
| SSE | `CanonStreamRouter` builds a router for every route | Register routes directly |
| Routing | `CanonRouter` keeps the prefix internally | Rename it |

`CanonResponse` keeps its prefix, because `Response` would hide FastAPI's class.

## Carry it out

Merge these steps before the next release, so applications migrate once:

1. Give `Composition` the drain.
2. Shrink the facade and rename the remaining types.
3. Apply the table for the rest of the repository.

Add no aliases. List each step in the [upgrade guide](24-upgrading.md).
