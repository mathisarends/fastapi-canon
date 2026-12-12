# 26. TypeScript client

[Generate the package](06-codegen.md#one-typescript-package) and import
`createClient` from its root.

## Authentication

Pass `headers` for static HTTP and SSE credentials. For rotating credentials,
use `auth`. Browser RPC accepts query parameters or subprotocols. WebRTC
signaling accepts query parameters.

```ts
const api = createClient({
  baseUrl,
  auth: {
    async getCredentials({ transport, url, signal }) {
      if (transport === "http" || transport === "sse") {
        return { headers: { Authorization: `Bearer ${await tokens.read(signal)}` } };
      }
      return { query: { ticket: await tokens.socketTicket(url, signal) } };
    },
    onCredentialsExpired: ({ signal }) => tokens.refresh(signal),
  },
});
```

After a 401, HTTP and SSE share one credential refresh across concurrent requests.
GET and HEAD retry once. Other methods return the original failure unless
`auth.allowWriteRetry({ transport, method, url })` explicitly allows a retry for
that endpoint. Enable it only when the operation can safely run twice. A write
that cannot be retried keeps its original 401 if the refresh fails.
RPC reconnects through its own expiry signal.

## HTTP

| Response | Result |
| --- | --- |
| JSON | Declared TypeScript type, without runtime validation |
| Text or download | `string` or `Blob` |
| Empty success | `undefined` |
| Declared redirect | Fetch `Response`. Browsers hide the location and report status `0`. |
| Canon problem | `ProblemError` with `error.problem` |
| Other HTTP failure | `HttpError` |

For several request media types, pass `body: { contentType, value }`.
Multipart uploads accept `File` or `Blob`. Optional scalar parameters set
to `null` are omitted. Required parameters and array elements must be non-null.

Declare explicit success status codes. Generation rejects `default` responses,
success ranges, custom parameter styles and form encodings, structured URL
parameters and external references.

The root exports `HttpProblem` for HTTP responses and `Problem` for errors
that can also occur inside a stream. Use `problemFrom(error)` to read either.
RPC connection failures throw `RpcClientError`.

## WebRTC

Each call opens a separate [media session](11-webrtc.md).

```ts
const session = await api.clock.connect({ interval_ms: 200 }, { signal, onTrack });
```

Close it with `await session.close()` or close the client to end all sessions.
