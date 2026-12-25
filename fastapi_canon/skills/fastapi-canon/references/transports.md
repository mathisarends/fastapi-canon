# Choose a transport

- **SSE** for typed HTTP updates. Set `response_class=EventSourceResponse`
  from `fastapi.sse` and annotate the generator with `AsyncIterator[T]`.
  Check access and existence with `@gate()` before streaming. Declared
  errors in the generator end the event stream with `canon.problem`.
- **WebSocket** for calls and message streams on one connection.
  Define `@tasks.ws.method()` and `@tasks.ws.stream()` on
  `tasks = Router(namespace="tasks")` and register it via `Feature(routers=[tasks])`.
  All routers share `/ws`. Pass `Router(websocket=WebSocket(path))` for a
  connection of its own below the router prefix.
- **Dedicated WebSocket** for binary streams (`@router.stream(path)`) or independent
  send and receive loops (`@router.socket(path)`).

Use [short scopes](resources.md) for database work between messages.

For WebRTC signaling, register an `@webrtc` peer generator in `Feature(webrtc=[...])`.
For MCP tools, declare `@router.mcp.tool(requires=..., raises=...)` and enable
`Composition(mcp=Mcp())`. Router gates and errors apply. Mount skills or a
FastMCP server with `McpMount`.
