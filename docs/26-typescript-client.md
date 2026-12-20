# 26. TypeScript client

[Generate the package](06-codegen.md#one-typescript-package) and import
`createClient` from its root.

## Authentication

With [0.38.0](24-upgrading.md#upgrade-to-0380), browser clients
can use a same-origin path and renew cookies without a `getCredentials` callback.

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
use `auth`. Browser RPC accepts query parameters or subprotocols.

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
| RPC socket closed with 1008 `credentials_expired` | The next call renews and reconnects, or at once with automatic reconnect. |

Allow write retries only for operations that can safely run twice. Sent RPC calls
are never replayed.

## HTTP

| Response | Result |
| --- | --- |
| JSON | Declared TypeScript type, without runtime validation |
| Text or download | `string` or `Blob` |
| Empty success | `undefined` |
| Declared redirect | Fetch `Response`. Browsers hide the location and report status `0`. |
| Canon problem | `ProblemError` with `error.problem` |
| Other HTTP error response | `HttpError` |
| Connection failure in 0.38.0 | `TransportError` with the original error in `cause` |

For several request media types, pass `body: { contentType, value }`.
Multipart uploads accept `File` or `Blob`. Optional scalar parameters set
to `null` are omitted. Required parameters and array elements must be non-null.

Declare explicit success status codes. Generation rejects `default` responses,
success ranges, custom parameter styles and form encodings, structured URL
parameters and external references.

The root exports `HttpProblem` for HTTP responses and `Problem` for errors
that can also occur inside a stream. Use `problemFrom(error)` to read either.
RPC connection failures throw `RpcClientError`.

