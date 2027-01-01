# 27. TanStack Query

Add `tanstack-query = true` to a [TypeScript target](06-codegen.md#one-typescript-package)
and install the `@tanstack/query-core` 5 version your adapter uses.

```toml
[codegen.targets.web]
language = "typescript"
output = "clients/web"
package-name = "@example/projects"
tanstack-query = true
```

## Read and write

```ts
import { createQueryOptions } from "@example/projects/query";

const { queries, mutations, keys } = createQueryOptions(api);

const projects = useQuery({
  ...queries.projects.list({ archived }, { timeoutMs: 3_000 }),
  staleTime: 60_000,
});

const rename = useMutation({
  ...mutations.projects.rename({ keepalive: true }),
  onSuccess: () =>
    queryClient.invalidateQueries({ queryKey: keys.projects.all }),
});
rename.mutate({ projectId, body: { name } });
```

Spread the same options into a Lit `createQueryController` or pass them to
`queryClient.query`. Inputs and results are those of the SDK method.

| Operation | Use |
| --- | --- |
| GET with a JSON result | `queries` and `keys` |
| POST, PUT, PATCH and DELETE with a JSON or empty result | `mutations` |
| Stream, download, redirect, text or a GET without a result | The SDK method |

| Request options | Behavior |
| --- | --- |
| `headers`, `timeoutMs`, `keepalive`, `cache` | Sent with the request and kept out of the key |
| `signal` on a query | TanStack Query supplies it and cancels the request |

## Keys

```ts
keys.projects.all; // ["projects"]
keys.projects.list(); // ["projects", "list"]
keys.projects.list({ archived: true }); // every input with these fields
queries.projects.list({ archived: true }).queryKey; // this input, typed

await queryClient.invalidateQueries({
  queryKey: keys.projects.list({ archived: true }),
  exact: true,
});
const project = queryClient.getQueryData(
  queries.projects.get({ projectId }).queryKey,
); // Project | undefined
```

Rename an operation called `all` and a namespace called `query` with
[`operation-names`](06-codegen.md#names).

## Errors

The SDK error arrives unchanged. Narrow it with [`problemFrom`](26-typescript-client.md#problems).

```ts
const project = useQuery(queries.projects.get({ projectId }));
const problem = api.projects.get.problemFrom(project.error);
```

## One cache per user

```ts
function openSession(token: string) {
  const api = createClient({
    baseUrl,
    auth: { getCredentials: () => ({ headers: { Authorization: token } }) },
  });
  return { api, queryClient: new QueryClient(), ...createQueryOptions(api) };
}

async function closeSession(session: ReturnType<typeof openSession>) {
  await session.queryClient.cancelQueries();
  session.queryClient.clear();
  await session.api.close();
}
```
