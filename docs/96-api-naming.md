# 96. API naming

These rules apply to every name that applications import. The tables list what
changes in `fastapi_canon.websockets` before the next release. Remove a table once
its changes are merged and keep the rules.

## Rules

1. The import path names the package. Write `WebSocketRouter`, not
   `CanonWebSocketRouter`.
2. `Rpc` marks JSON-RPC: its messages, errors, request scopes and server. A type that
   raw sockets or binary streams also use has no prefix.
3. A type for one transport names it when the short name is ambiguous, as in
   `StreamScope` and `SocketEndpoint`.
4. Exceptions end in `Error`. Signals that end a connection or an input do not:
   `Disconnect`, `Reject`, `StreamClose` and `InputEnded`.
5. Export a name only when a guide shows it or a public signature uses it.
6. A method that only Canon calls is private.

## Current state

`fastapi_canon.websockets` exports 78 names, and the guides mention 27 of them.
Version 0.39 removed the prefix from twelve types, such as `Limits`, `Connection`
and `Middleware`. Their counterparts, such as `RpcDrain` and `RpcRejection`, still
carry it.

## Rename

| Area | Today | New name |
| --- | --- | --- |
| Router | `CanonWebSocketRouter` | `WebSocketRouter` |
| Rejections | `RpcReject` | `Reject` |
| | `RpcRejection` | `Rejection` |
| | `RpcRejections` | `Rejections` |
| | `RpcRejectionMapper` | `RejectionMapper` |
| | `RpcRejectionDeclaration` | `RejectionDeclaration` |
| Errors | `RpcErrorBinding` | `ErrorBinding` |
| Connections | `RpcConnectionClose` | `ConnectionClose` |
| | `RpcConnectionScope` | `ConnectionScope` |
| | `RpcConnectionOutcome` | `ConnectionOutcome` |
| | `RpcDrain` | `Drain` |
| | `RpcBeforeAccept` | `BeforeAccept` |
| | `RpcMiddlewareLike` | `MiddlewareLike` |
| | `RpcWebSocket` | `WebSocketTransport` |
| Endpoints | `RpcEndpointInfo` | `EndpointInfo` |
| | `RpcSocketEndpoint` | `SocketEndpoint` |
| | `RpcStreamEndpoint` | `StreamEndpoint` |
| | `RpcStreamEndpointInfo` | `StreamEndpointInfo` |
| Streams | `RpcStreamClose` | `StreamClose` |
| | `RpcStreamDirection` | `StreamDirection` |
| | `RpcStreamScope` | `StreamScope` |
| | `RpcStreamOutcome` | `StreamOutcome` |
| | `RpcInputEnded` | `InputEnded` |
| Resolvers | `RpcResolver` | `Resolver` |
| | `RpcResolverLike` | `ResolverLike` |
| | `RpcResolverScope` | `ResolverScope` |
| Contract | `RpcContract` | `WebSocketContract` |

`RpcWebSocket` cannot become `WebSocket`, because that name declares an endpoint.
In `fastapi_canon.websockets.testing`, `RpcTestHandshakeRejected` becomes
`HandshakeRejectedError` and `RpcTestConnectionClosed` becomes
`ConnectionClosedError`.

## Keep the prefix

These names describe JSON-RPC itself:

- Errors: `RpcError`, `RpcErrorCode`, `RpcErrorDeclaration`, `RpcErrorMapper`,
  `RpcValidationIssue` and the eight built-in errors, such as `RpcParseError`.
- Requests: `RpcRequestContext`, `RpcRequestScope`, `RpcRequestOutcome` and
  `RpcRequestId`.
- Responses: `RpcSuccess`, `RpcFailure` and `RpcResponseMessage`.
- Server: `RpcServer`, `RpcProtocol`, `RpcEndpoint` and the test client
  `RpcTestClient`.

## Remove

| Name | Instead |
| --- | --- |
| `CanonWebSocketRouter.endpoint()` | The endpoint returned by `router.socket()` or `router.stream()` |
| `RpcLookupError` | `ConfigurationError` when no resolver is configured |
| `RpcStateError` | `CanonStateError` from `fastapi_canon.errors` |
| `error_message` | Delete it. Nothing calls it. |
| `RpcCodec`, `RpcNotification`, `RpcInputEndMessage`, `RpcInputMessageType`, `LOGGER_NAME`, `call_scope` | Keep them internal |
| `fastapi_canon.websockets.__version__` | `fastapi_canon.__version__` |

On the router, `socket()`, `stream()`, `mount()`, `serve()`, `contract()`, `match()`
and `drain` stay public. `bind_definition()`, `error_registries`, `freeze()`,
`endpoints`, `protocol` and `version` become internal.

## Open decisions

| Question | Recommendation |
| --- | --- |
| Does `CanonResponse` lose its prefix? | Keep it. `Response` would hide FastAPI's class in the same modules. |
| `rejects=` takes declarations and `rejections=` a function. Are the names too close? | Rename `rejections=` to `rejection_mapper=`, like `error_mapper=`. Drop its mapping form and `Rejections`, because `rejects=` covers it. |
| Is `WebSocketRouter` public? | Yes, for custom resolvers, hooks and handshakes. Add it to the [public API](21-public-api.md#public-namespaces). |

## Carry it out

1. Make all changes in one pull request, so applications update their imports once.
2. Add no aliases. List every old and new name in the [upgrade guide](24-upgrading.md).
3. Keep wire formats and generated clients byte-identical.
4. Update names that `fastapi_canon.checks` and `fastapi-canon explain` hold as text.
