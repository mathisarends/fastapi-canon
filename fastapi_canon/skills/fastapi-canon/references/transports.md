# Choose a transport

- **SSE** for typed HTTP updates. Use `@router.sse.get(path)` or
  `@router.sse.post(path)` and annotate the generator with `AsyncIterator[T]`.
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

For WebRTC signaling, yield one peer per viewer from `@router.webrtc(path)`.
For MCP tools, bind `mcp = router.mcp`, declare `@mcp.tool(requires=..., raises=...)` and enable
`Application(integrations=[Mcp()])`. Router gates and errors apply to these tools.
A tool stacked on a route takes the route's `raises=`, so write the errors once.
`McpMount` inherits application gates. Override with `requires=` on the mount.
Use `Mcp(auth=...)` for endpoint authentication.
