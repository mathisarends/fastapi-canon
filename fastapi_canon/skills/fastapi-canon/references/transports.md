# Choose a transport

- **SSE** for typed HTTP updates. Set `response_class=EventSourceResponse`
  from `fastapi.sse` and annotate the generator with `AsyncIterator[T]`.
  Check access and existence with `@gate` before streaming. Declared
  errors in the generator end the stream with `canon.problem`.
- **WebSocket RPC** for calls and JSON subscriptions on one connection.
  Define `@tasks.method()` and `@tasks.stream()` on a `WebSocketNamespace`
  and list it in `WebSocket(path, namespaces=[tasks])`. Use `router.include_websocket(socket)` to inherit
  prefix and gates, or register it directly via `Feature(sockets=[socket])`.
- **Dedicated WebSocket** for binary streams (`@router.stream`) or independent
  send and receive loops (`@router.socket`).

Use [short scopes](resources.md) for database work between messages.

For WebRTC signaling, register an `@webrtc` peer generator in `FeatureIntegrations`.
For MCP tools, mount a feature's `McpServer` with `McpMount` and enable
`AppIntegrations(mcp=Mcp())`. Use `Inject` from `fastapi_canon.integrations.mcp`
in tools.
