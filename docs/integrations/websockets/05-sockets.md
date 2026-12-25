# Sockets

Use `@router.socket(path)` for message-based WebSockets.

| Handler | Use it for |
| --- | --- |
| `async def ping(message: Ping) -> Pong` | [One typed reply per message](#typed-json-messages) |
| `socket: Inject[Socket[Ping, Pong]]` | [A typed socket](#typed-sockets) that sends at any time |
| `socket: Inject[Socket]` | [Untouched text and binary](#declare-and-mount-an-untyped-socket), for example to proxy CDP |
| `socket: Inject[TextSocket]` or `Inject[BinarySocket]` | [Untouched messages of one type](#accept-one-message-type) |

For media and uploads, use a [binary stream](04-binary-streams.md). `@router.socket(path)` accepts
the connection options of `WebSocket`.

## Typed JSON messages

Each message gets one reply.

```python
from pydantic import BaseModel, ConfigDict

from fastapi_canon import Router


class Ping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: int


class Pong(BaseModel):
    value: int


router = Router(prefix="/messages", namespace="messages")


@router.socket("/ping")
async def ping(message: Ping) -> Pong:
    return Pong(value=message.value + 1)
```

- The first parameter without `Inject[...]` is the message. Further ones are path
  variables.
- Messages are handled one after another. Injected services live for one message.
- Validation is strict. Set `extra="forbid"` to reject unknown fields.
- Returning `None` sends JSON `null`.

| Invalid message | Close code |
| --- | --- |
| From the client | 1002 `validation_error` |
| From your handler | 1011 `internal_error` |

The close reason never contains the payload or validation details.

Generated clients send and receive the same types:

```python
async with client.messages.ping() as socket:
    await socket.send(Ping(value=41))
    response = await socket.receive()  # Pong
```

```typescript
await using socket = await client.messages.ping();
await socket.send({ value: 41 });
const response = await socket.receive(); // Pong
```

Python clients validate messages. TypeScript clients only type them. The
[typed socket example](../../../examples/websockets/typed_socket/README.md) includes
both.

## Typed sockets

The handler owns the loop. Declare `Socket[Incoming, Outgoing]`.

```python
from fastapi_canon import Inject
from fastapi_canon.websockets import Socket


type PingSocket = Socket[Ping, Pong]


@router.socket("/session")
async def session(socket: Inject[PingSocket]) -> None:
    await socket.send(Pong(value=0))  # An unsolicited initial message.
    async for message in socket:
        await socket.send(Pong(value=message.value))
        await socket.send(Pong(value=message.value + 1))
```

Unions such as `Socket[Command, Reply | Event]` work too. Messages are validated as
above. Injected services live as long as the connection.

## Declare and mount an untyped socket

Canon passes each message on unchanged. This proxy forwards a browser's CDP
connection:

```python
import asyncio

from fastapi_canon import Error, Inject, Router
from fastapi_canon.websockets import Socket


class BrowserNotFound(Exception): ...


class CdpUnavailable(Exception): ...


browser_not_found = Error(error=BrowserNotFound, status=404, code="browser_not_found")
cdp_unavailable = Error(error=CdpUnavailable, status=502, code="cdp_unavailable")

router = Router(prefix="/browser", namespace="browser")


@router.socket("/cdp", raises=[browser_not_found, cdp_unavailable])
async def cdp(socket: Inject[Socket], browsers: Inject[BrowserService]) -> None:
    async with browsers.connect_page_cdp() as upstream:

        async def to_upstream() -> None:
            async for message in socket:
                await upstream.send(message)

        async with asyncio.TaskGroup() as group:
            forwarding = group.create_task(to_upstream())
            async for message in upstream:
                await socket.send(message)
            forwarding.cancel()
```

Parameters without `Inject[...]` are
[path variables](04-binary-streams.md#path-variables). Read
[query inputs](04-binary-streams.md#query-inputs) in a gate.

## Accept one message type

Inject `TextSocket` or `BinarySocket`. Messages are `str` or `bytes` in both
directions, and the other type closes the socket with 1002.

```python
from fastapi_canon.websockets import BinarySocket, TextSocket


@router.socket("/cdp")
async def cdp(socket: Inject[TextSocket], browser: Inject[Browser]) -> None:
    async for message in socket:  # str
        await browser.send(message)


@router.socket("/rfb")
async def rfb(socket: Inject[BinarySocket], display: Inject[Display]) -> None:
    async for frame in socket:  # bytes
        await display.write(frame)
```

Generated clients type these sockets the same way: `str` or `bytes` in Python,
`string` or `ArrayBuffer` in TypeScript.

## Declare the protocol

Use `protocol=` for metadata only. It leaves messages unchanged.

```python
from fastapi_canon.websockets import SocketProtocol, TextSocket

CDP = SocketProtocol(
    name="cdp",
    version="1.3",
    schemas=(
        "https://raw.githubusercontent.com/ChromeDevTools/devtools-protocol/master/json/browser_protocol.json",
        "https://raw.githubusercontent.com/ChromeDevTools/devtools-protocol/master/json/js_protocol.json",
    ),
)


@router.socket("/cdp", protocol=CDP)
async def cdp(socket: Inject[TextSocket], browsers: Inject[BrowserService]) -> None: ...
```

| Field | Meaning |
|---|---|
| `name` | Lowercase identifier for selecting bindings |
| `version` | Protocol version |
| `encoding` | Payload encoding (default `json`) |
| `schemas` | Specification URIs relative to the contract or absolute |

## Send and receive

Send and receive `str` for text or `bytes` for binary. If `send()` blocks beyond
`Limits.send_timeout_seconds`, Canon closes with 1008.

## Lifecycle and closure

Failures before the handler runs reject the handshake. Later failures close the socket.

| Situation | Close |
|---|---|
| The handler returns | 1000 |
| `await socket.close(code, reason=...)` | the given code and reason |
| An error in `raises=` | [the code for its status](03-connections-and-lifecycle.md#report-connection-failures), with `code` as the reason |
| Any other exception | 1011 `internal_error` |

Canon also unwraps exceptions from an `asyncio.TaskGroup`. Clients never see the text
of an exception.

On disconnect or shutdown, Canon cancels the handler. Use `async with` to release
upstream connections.

## Test a socket

Use [`WebSocketTestClient`](13-deployment-and-testing.md#test-the-application) with
`send_message()` and `next_message()`.

## Contract and generated clients

Set the base URL on the [SDK](08-clients.md). Pass path arguments unescaped.
Sockets and binary streams work without a router namespace.

```python
async with AutomationClient("https://api.example.com") as client:
    async with client.browser.cdp() as socket:
        await socket.send('{"id": 1, "method": "Page.enable"}')
        async for message in socket:
            ...  # str for text, bytes for binary
```

```ts
await using client = createClient({ baseUrl: "https://api.example.com" });
await using socket = await client.browser.cdp();
await socket.send(JSON.stringify({ id: 1, method: "Page.enable" }));
for await (const message of socket) {
  // string for text, ArrayBuffer for binary
}
```

Leaving the block closes the socket. Read buffered messages before handling
a server close. A normal close ends the loop.
Other closes raise the [same errors as binary streams](04-binary-streams.md#binary-stream-errors):
`WebSocketRefusedError` (1008) or `WebSocketFailedError`. Read `error.code` for the
Canon code and `error.close_code` or `error.closeCode` for the number.
Sockets do not reconnect.

## Typed protocol clients

Write a binding to wrap the default `Socket` in a protocol session.

```python
from fastapi_canon.websockets.codegen.bindings import (
    BindingContext,
    ProtocolBinding,
    SocketBinding,
)


class CalcBinding:
    protocol = "calc"
    accepts_typed_messages = False

    def bind(self, context: BindingContext) -> SocketBinding:
        if context.language == "python":
            return SocketBinding("calc", PYTHON_SOURCE, "open_calc", "CalcSession")
        return SocketBinding("calc", TYPESCRIPT_SOURCE, "openCalc", "CalcSession")


BINDING: ProtocolBinding = CalcBinding()
```

Import binding types from `<package>.websocket.bindings.<module>` in Python
or `<package-name>/bindings/<module>` in TypeScript. The socket method uses
the binding's `open` function to return a session.

| Language | `open` receives | The socket method returns |
|---|---|---|
| Python | `AbstractAsyncContextManager[Socket]` | `AbstractAsyncContextManager[session]` from `open` |
| TypeScript | the opened `Socket` | `Promise<session>`; `open` may return the session or a promise of it |

`context.schemas()` reads the protocol's schemas, so a binding can generate typed
commands. Install the packages that your binding imports yourself.

Select bindings on the target in `fastapi-canon.toml`:

```toml
[codegen.targets.python]
transports = ["websocket"]
language = "python"
output = "python"
package = "calc_client"
client-name = "CalculatorClient"
bindings = ["calc_binding:BINDING"]
```

A `module:attr` reference resolves next to the config file. To select a packaged
binding by name, register it in the `fastapi_canon.websockets.socket_bindings` entry
point group.

The [socket protocol example](../../../examples/websockets/socket_protocol/README.md)
binds a small CDP-like protocol in both languages.

### Configure a TypeScript session

Pass options after path inputs. Without inputs pass only options.
`signal` cancels setup and closes built-in sockets and binary streams.

```ts
const session = await client.rooms.watch(
  { room: "lobby" },
  { signal: controller.signal, onGreeting: showRoom },
);
```

For custom options, export `Options` and set `options="Options"` on
`SocketBinding`. The opener receives `(socket, options)`. Canon closes
the socket on setup failure.

For JSON, set `accepts_typed_messages = True`. Find operations in
`context.sockets`. Import `BoundSockets` from `"../sockets"` and accept
`BoundSockets["rooms.watch"]`. Canon handles JSON.

[Back to documentation](../../04-websockets.md)
