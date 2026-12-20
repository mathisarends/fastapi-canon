# JSON-RPC protocol

RPC endpoints speak JSON-RPC 2.0. You only need this page to write your own client
or transport.

- `params` is always an object. Positional arrays are rejected.
- A request has an integer or string `id` and gets one response.
- A notification has no `id` and gets no response.
- A batch gets one array with the responses to its requests.

Reusing the `id` of a running request closes the connection with 1002.

## Request cancellation

Send this notification on the same socket to stop a request:

```json
{"jsonrpc":"2.0","method":"$/cancelRequest","params":{"id":42}}
```

The original request then fails after its cleanup:

```json
{"jsonrpc":"2.0","id":42,"error":{"code":-32800,"message":"Request cancelled","data":{"code":"request_cancelled","details":null}}}
```

- The `id` must have the same type. `42` and `"42"` are different requests.
- Unknown and finished requests are ignored, as are malformed cancellations.
- The request can still succeed if it finishes first.
- Cancellation also reaches queued requests, even when the connection is busy.

The generated clients send it for you after a
[timeout or cancellation](08-clients.md#cancel-a-request). Custom transports built
on `RpcServer.handle()` must track their own requests.

## Heartbeat

`$/ping` without params returns `null`. It bypasses request limits, so a busy
connection still answers. Method names cannot start with `$/`.

## Request metadata

A request can carry tracing data in a top-level `meta` object. See
[per-request trace context](09-observability.md#per-request-trace-context).

## OpenRPC extensions

| Extension | Describes |
| --- | --- |
| `x-rpc-request-cancellation` | The cancel notification and its error code |
| `x-rpc-request-timeout` | A method's deadline in seconds. Null disables it. |
| `x-rpc-request-metadata` | Support for `meta` |
| `x-rpc-heartbeat` | Support for `$/ping` |
| `x-rpc-streams` | [Message streams](02-message-streams.md) |
| `x-rpckit-binary-streams` | [Binary streams](04-streams.md) |
| `x-rpckit-sockets` | [Sockets](05-sockets.md) |

[Back to documentation](../../04-websockets.md)
