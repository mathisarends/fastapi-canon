# Examples

Declare WebSocket handlers on a `Router`. The application serves them at `/ws`.

```python
from fastapi_canon import Composition, Feature, Router, WebSocket, public

tasks = Router(namespace="tasks", requires=public)


@tasks.ws.method()
async def count() -> int:
    return 3


feature = Feature(name="tasks", routers=[tasks])
composition = Composition(features=[feature], websocket=WebSocket(requires=public))
```

Binary streams and sockets use `@router.stream()` and `@router.socket()`.
Each file is standalone and executable.

- [`authenticated.py`](authenticated.py) authenticates the WebSocket handshake,
  binds the login to the Dishka connection scope and closes the connection when
  the credentials expire.
- [`basic.py`](basic.py) declares a typed method with an injected service, sends
  one JSON-RPC request and prints the response.
- [`features.py`](features.py) combines two routers on one versioned
  endpoint.
- [`message_streams.py`](message_streams.py) exposes a typed message stream of job changes
  that the client opens explicitly.
- [`schemas.py`](schemas.py) exports the OpenRPC document of an application.
- [`generated_clients`](generated_clients) contains inspectable Python and
  TypeScript clients generated from
  [`automation.py`](generated_clients/automation.py). That module declares
  methods, a message stream, binary streams and a raw socket. Its contract is
  [`contracts/openrpc.json`](generated_clients/contracts/openrpc.json). The
  binary streams generate
  [`streams.py`](generated_clients/python/automation_client/websocket/streams.py) and
  [`streams.ts`](generated_clients/typescript/src/transport/websocket/streams.ts). Regenerate the
  contract and both clients from this directory's
  [`fastapi-canon.toml`](generated_clients/fastapi-canon.toml):

  ```bash
  uv run fastapi-canon generate \
    --config examples/websockets/generated_clients/fastapi-canon.toml
  ```
- [`socket_protocol`](socket_protocol/README.md) declares a small CDP-shaped
  protocol on a socket and plugs typed Python and TypeScript clients for it
  into the SDK generator.
- [`typed_socket`](typed_socket/README.md) declares an annotated message handler,
  validates incoming and outgoing JSON with Pydantic, and includes generated
  Python and TypeScript clients exercised against a live FastAPI server.

Run an example from the repository root:

```bash
uv run python examples/websockets/basic.py
uv run python examples/websockets/features.py
uv run python examples/websockets/message_streams.py
uv run python examples/websockets/schemas.py
```
