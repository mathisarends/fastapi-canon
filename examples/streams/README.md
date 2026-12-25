# Typed event streams with Canon errors

A runnable SSE feature: authenticated GET and POST event streams of a discriminated
event union, declared with `response_class=EventSourceResponse`. See
[streaming](../../docs/03-streaming.md) for the complete API.

```console
uv run --with uvicorn uvicorn examples.streams.app:app
curl -N -H "Authorization: Bearer demo" http://127.0.0.1:8000/runs/1/events
```

Omit the header for a `401` problem, use `Bearer forbidden` for a normalized
`403`, or request run `0` for a `404` problem. All of them are returned before the
event stream starts.

## What the example shows

- `Router(prefix="/runs", raises=[...])` shares
  authentication and error contracts between both event stream operations.
- `@router.post(..., response_class=EventSourceResponse)` accepts a typed JSON body.
- Resource checks run in dependencies, so they fail as HTTP problems before
  the response starts. Generator code always runs after the response starts.
- The generator opens a short `ServiceScope` to materialize its events instead
  of keeping a request-scoped service alive for the whole event stream.
- `Feature` collects the router's error catalog; `Composition` installs the
  problem handlers, OpenAPI compiler and Dishka container.

## Contracts and clients

Export the OpenAPI document, which contains the typed SSE events and problem
schemas:

```console
uv run --locked fastapi-canon contracts export --app examples.streams.app:app --output-dir contracts
```

[Generate a client](../../docs/06-codegen.md) with `transports = ["sse"]` for event streams alone
or `transports = ["http", "sse"]` to include HTTP operations.

## Tests

```console
uv run --locked pytest tests/integration/integrations/test_streams.py
```
