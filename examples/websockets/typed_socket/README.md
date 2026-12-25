# Typed JSON socket

`ping.py` declares `async def ping(message: Ping) -> Pong`. The handler receives
one validated `Ping` and returns a `Pong`; the library owns the connection loop.
Malformed messages never reach the handler;
the transport adds no JSON-RPC envelope to these messages.

Use `client.messages.health()` to exercise a JSON-RPC method in the same SDK.

The connection handler `session(socket: Inject[PingSocket])` infers the same JSON
validation from `type PingSocket = Socket[Ping, Pong]`, with no second type
declaration. It sends an initial `Pong(value=0)` before receiving input and sends
two messages per `Ping`. This handler owns its loop and keeps one dependency scope
per connection. Both generated clients exercise this flow as well as the managed
message handler. Bare `Socket` remains transparent text/binary transport.

```console
uv run --locked uvicorn examples.websockets.typed_socket.ping:app
uv run --locked fastapi-canon generate --config examples/websockets/typed_socket/fastapi-canon.toml
```

Add `python` to `PYTHONPATH` and import from the generated package.

```python
from ping_client import Ping, TypedSocketClient

async with TypedSocketClient("http://localhost:8000") as client:
    async with client.messages.ping() as socket:
        await socket.send(Ping(value=41))
        result = await socket.receive()
        assert result.value == 42
```

Build the TypeScript package with `pnpm exec tsc -p typescript` and install it locally.

```typescript
import { createClient } from "@example/typed-socket";

await using client = createClient({ baseUrl: "http://localhost:8000" });
await using socket = await client.messages.ping();
await socket.send({ type: "ping", value: 41 });
const result = await socket.receive();
console.log(result.value);
```

The SDK exposes `Socket<Pong, Ping>`: receive `Pong`, send `Ping`. TypeScript's
payload types are static; runtime Pydantic validation runs on the server. The
Python SDK also validates against its generated models. See the [socket guide](../../../docs/integrations/websockets/05-sockets.md#typed-json-messages)
for validation, close codes, schema support, and protocol-binding boundaries.

`tests/unit/websockets/test_typed_socket_example.py` compiles the TypeScript caller with negative
type checks and drives both clients against a live uvicorn server.
