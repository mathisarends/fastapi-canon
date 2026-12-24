# 26. TypeScript client

[Generate the package](06-codegen.md#one-typescript-package) and import
`createClient` from its root.

## Authentication

Browser clients can use a same-origin path and renew cookies without a
`getCredentials` callback.

```ts
const api = createClient({
  baseUrl: "/",
  credentials: "include",
  auth: { onCredentialsExpired: renewSession },
});
```

HTTP, SSE and WebSockets resolve paths against the page URL. Outside a browser,
pass an absolute URL. Supply `fetch` to reuse an existing HTTP client for HTTP
and SSE. Use a separate request for renewal.

Pass `headers` for static HTTP and SSE credentials. For rotating credentials,
use `auth`. Browser WebSockets accept query parameters or subprotocols.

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

When credentials expire:

| Transport | What happens |
| --- | --- |
| HTTP and SSE after a 401 | Concurrent requests share one refresh. GET and HEAD then retry once. |
| Other HTTP methods | Return the original 401 unless `auth.allowWriteRetry({ transport, method, url })` allows the retry. |
| WebSocket closed with 1008 `credentials_expired` | The next call renews and reconnects, or at once with automatic reconnect. |
| Shared or session WebSocket refused with 401, or without a visible status | Renews once and retries the handshake once. |

Browsers and Node's built-in `WebSocket` hide why a handshake failed. The callback
then runs with `confirmed: false`, also when the server is down or answers 403. Renew,
but do not sign the user out on that alone.

WebSockets renew again only after a connection stayed open for `reconnectMaxDelayMs`,
five seconds by default, or after a minute. If a new connection closes with
`credentials_expired` before that, the client stops reconnecting.

Allow write retries only for operations that can safely run twice. Sent WebSocket calls
are never replayed.

## Reconnect

```ts
const api = createClient({
  baseUrl,
  auth,
  websocket: { reconnect: true, reconnectMaxAttempts: 20 },
});
for await (const event of await api.home.watch({ signal })) apply(event);
```

Shared calls open their socket on first use, so reconnecting covers the first
connection too. A call waits for the server up to its `requestTimeoutMs`, or without
a limit if you pass `null`. A stream waits until you abort its `signal` or
`reconnectMaxAttempts` is used up.

With `auth`, the limit defaults to three attempts and the retry after a renewal uses
one. Raise it to wait for a server that restarts. Without `auth`, or with `null`,
there is no limit.

A policy close or a visible 401, 403 or 404 fails at once. Browsers and Node's
built-in `WebSocket` hide the status, so there a server that always refuses is retried
until the limit. The first connection of a session from `connect({ reconnect: true })`
is not retried.

## HTTP

| Response | Result |
| --- | --- |
| JSON | Declared TypeScript type, without runtime validation |
| Text or download | `string` or `Blob` |
| Empty success | `undefined` |
| Declared redirect | Fetch `Response`. Browsers hide the location and report status `0`. |
| Canon problem | `ProblemError` with `error.problem` |
| Other HTTP error response | `HttpError` |
| Connection failure | `TransportError` with the original error in `cause` |

For several request media types, pass `body: { contentType, value }`.
Multipart uploads accept `File` or `Blob`. Optional scalar parameters set
to `null` are omitted. Required parameters and array elements must be non-null.

Declare explicit success status codes. Generation rejects `default` responses,
success ranges, custom parameter styles and form encodings, structured URL
parameters and external references.

The root exports `HttpProblem` for HTTP responses and `Problem` for errors
that can also occur inside a stream. Use `problemFrom(error)` to read either.
WebSocket connection failures throw `WebSocketClientError`.

