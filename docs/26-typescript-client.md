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

Return `false` from `onCredentialsExpired` to keep the original 401, for example
for the login request:

```ts
onCredentialsExpired: ({ url, signal }) =>
  url.pathname.endsWith("/auth/login") ? false : renew(signal),
```

Declining applies to the HTTP or SSE request that asked. WebSockets ignore it.

Allow write retries only for operations that can safely run twice. Sent WebSocket calls
are never replayed.

## Reconnect

Use a target with `websocket` and import its connection types from the package
root. Only targets with HTTP or SSE accept fetch options like `credentials`.

```ts
import { createClient, type WebSocketOptions } from "@example/projects";

const websocket: WebSocketOptions = { reconnect: true, reconnectMaxAttempts: 20 };
const api = createClient({ baseUrl, auth, websocket });
for await (const event of await api.home.watch({ signal })) apply(event);
```

Shared calls open their socket on first use, so reconnecting covers the first
connection too. A call waits for the server up to its `requestTimeoutMs`, or without
a limit if you pass `null`. An event stream waits until you abort its `signal` or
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
| Canon problem | [`ProblemError`](#problems) |
| Other HTTP error response | `HttpError` |
| Undeclared media type or invalid JSON | `ProtocolError` |
| Connection failure | `TransportError` with the original error in `cause` |

Pass `headers`, `signal`, `keepalive` or `cache` for one request:

```ts
await api.sessions.end({ sessionId: id }, { keepalive: true });
```

For several request media types, pass `body: { contentType, value }`.
Multipart uploads accept `File` or `Blob`. Optional scalar parameters set
to `null` are omitted. Required parameters and array elements must be non-null.

Declare explicit success status codes. Generation rejects `default` responses,
success ranges, custom parameter styles and form encodings, structured URL
parameters and external references.

To feed another generator with Canon's method names, read `operations` in
`.canon-app-sdk.json`. It maps each operation to its route and client method.

## Field names

Pass `api.projects.get({ projectId: 42, includeMembers: true })` for
`project_id` and `include_members`. Read declared fields like `project.ownerId`
in responses, events and error extensions. Keep dictionary keys as supplied,
for example `project.labels["external_id"]`. Validation paths use wire names.

## Problems

Import `ApiError` from the SDK root. When `error instanceof ApiError`, branch on
`error.code`. For `validation_error`, each entry in `error.issues` gives a `path`,
`message` and `code`.

`problemFrom(error)` reads a problem received over HTTP, SSE or a WebSocket and
returns `null` for other failures. Compare its `code` to get the declared extensions:

```ts
const problem = problemFrom(error);
switch (problem?.code) {
  case "home_rejected":
    return show(problem.reason);
  case "device_not_found":
    return show(problem.deviceId);
}
```

For a single code, use `problemFrom(error, "home_rejected")?.reason`. Annotate the
result as `Problem | null` to compare a code that your contract does not declare.

`HttpProblem` always has a `status`. A problem inside an event stream or WebSocket has none.
See the [error tree](06-codegen.md#errors-in-clients) for the other classes.

