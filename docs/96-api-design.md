# 96. API design

Apply these rules to every change of the public API.

## Rules

1. **One way per task.** Delete a second way. Do not document it as advanced.
2. **One declaration per fact.** `raises=` lists failures, `requires=` checks access and
   `Inject` supplies services. Canon derives what each transport sends.
3. **One type per concept.** `Error` describes a failure on every transport.
4. **Canon assembles.** Applications declare features, routers and sockets. They do not
   mount, serve or export by hand.
5. **Short names.** The import path names the package and the transport, so names carry
   no `Canon` prefix. Generated clients use `WebSocket` to keep clear of your models.
6. **Small facades.** Export a name only when a guide shows it.

## One failure, one declaration

A handshake is an HTTP request, so it can carry every status. `raises=` accepts any
`Error`, and the moment of failure chooses the form:

| Failure | Client receives |
| --- | --- |
| Before acceptance | The status with Problem Details |
| WebSocket call or message stream | A JSON-RPC error with the problem |
| Socket or binary stream after acceptance | A close with `code` as the reason |

Clients branch on `code`. Titles and numeric JSON-RPC codes carry no decision.

## One assembly

`Composition` is the only way to assemble an application. It keeps gates, errors and
scopes complete, and it owns one drain for all WebSocket connections.

## One small facade

`fastapi_canon.websockets` exports what handlers, settings and middleware use:

- Handlers: `Socket`, `TextSocket`, `BinarySocket`, `SocketMessage`, `BinaryInput`,
  `BinaryOutput`, `Connection`, `ConnectionClose`, `Disconnect` and `InputEnded`.
- Settings: `SocketProtocol`, `Limits` and `Drain`.
- Annotations: `WebSocketRoutes`, the type of `router.ws`.
- Middleware: `Middleware`, `ConnectionScope`, `RequestScope`, `StreamScope` and the
  matching `ConnectionOutcome`, `RequestOutcome` and `StreamOutcome`.

Import `WebSocket` from `fastapi_canon` only. JSON-RPC stays
the wire format, but server code no longer names it.

`CanonResponse` keeps its prefix, because `Response` would hide FastAPI's class.
`WebSocket` is the exception: it hides a FastAPI class that only native
`@router.websocket` handlers need.

## One client generator

`fastapi-canon generate` reads one configuration and writes every client. A new client
format is a generator, selected by a target. `contracts export` writes only the
documents.

## Change the API

Replace a name without an alias and list the change in the
[upgrade guide](24-upgrading.md).
