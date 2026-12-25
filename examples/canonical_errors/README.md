# Projects API

Try the [quickstart](../../docs/01-quickstart.md) with HTTP, SSE and
WebSockets. Start the server from the repository root.

```console
uv run --frozen uvicorn examples.canonical_errors.app:app --reload
```

In another terminal, generate the [app SDKs](../../docs/06-codegen.md).

```console
cd examples/canonical_errors
uv run fastapi-canon generate
uv run fastapi-canon generate --check --diff
```

Use `dist/python/projects_client` or `dist/web`. Call `projects.get`,
iterate `projects.events` and call `projects.cancel`. Project 1 succeeds.
Project 0 fails before streaming. Project 2 emits one event and then raises
`project_missing`.

## Replace a version-1 SDK consumer

Use one SDK per language. From the repository root, run the Python consumer
or compile the TypeScript example.

```console
uv run --frozen python -m examples.canonical_errors.consumer --project-id 1
pnpm exec tsc -p examples/canonical_errors/tsconfig.json
```

[consumer.py](consumer.py) borrows an HTTPX2 pool and closes the event stream
on early exit. [consumer.ts](consumer.ts) shares one client per signed-in user.
Pass your session refresh function to `projectsClient` and close the client
when the user signs out.

```typescript
const api = projectsClient(baseUrl, refreshSession);
try {
  const project = await api.projects.get({ projectId: 1 });
  await readEvents(api, project.id);
  await api.projects.cancel({ projectId: project.id });
} finally {
  await api.close();
}
```

Catch `ProblemError` and check `error.code` for `project_missing` on all three
transports. In TypeScript, use `problemFrom(error, "project_missing")` to
read the typed `replacement` field.

See [version-1 migration](../../docs/24-upgrading.md#codegen-version-1-to-2).
