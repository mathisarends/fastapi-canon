# Transports

All transports reuse the feature's services and `Error` definitions.

```python
from fastapi_canon import WebSocket


@router.get("/events", response_class=EventSourceResponse, raises=[PROJECT_MISSING])
async def events(projects: Inject[ProjectService]) -> AsyncIterator[ProjectEvent]:
    async for event in projects.events():
        yield event  # projects.events() can raise ProjectMissing after yielding


socket = WebSocket("/rpc", default_namespace="projects")


@socket.method("rename", raises=[PROJECT_MISSING])
async def rename(
    project_id: int, title: str, projects: Inject[ProjectService]
) -> ProjectResponse: ...


feature = Feature(name="projects", routers=[router], sockets=[socket])
```

- SSE runs after the response starts. Inject APP-scoped services or use an
  APP-scoped `ServiceScope` to open short scopes. Let declared errors propagate
  so Canon sends the terminal `canon.problem` event.
- Use `@socket.method()` for one result, `@socket.stream()` for a client-opened
  JSON sequence and `@router.stream(path)` for a dedicated binary WebSocket.
- `default_namespace` only prefixes direct methods and streams.
  `socket.namespace("tasks")` adds `tasks` on the same path.
  Use `router.include_websocket(socket)` to inherit a router prefix and gates.
- If an RPC method is missing, run `fastapi-canon inspect backend.app:create_app --rpc`
  to see the methods captured at each mount.
- MCP: `McpServer` + `McpMount` on the feature, `Mcp()` on the composition.
- Clients: configure `[codegen]` in `fastapi-canon.toml`, run
  `fastapi-canon generate`; CI runs `generate --check --diff`.

Guides: [streaming](https://github.com/mathisarends/fastapi-canon/blob/main/docs/03-streaming.md),
[WebSockets](https://github.com/mathisarends/fastapi-canon/blob/main/docs/04-websockets.md),
[codegen](https://github.com/mathisarends/fastapi-canon/blob/main/docs/06-codegen.md),
[MCP](https://github.com/mathisarends/fastapi-canon/blob/main/docs/12-mcp.md).
