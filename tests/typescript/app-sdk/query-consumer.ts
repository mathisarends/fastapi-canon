import {
  createMutationController,
  createQueryController,
} from "@tanstack/lit-query";
import {
  MutationObserver,
  QueryClient,
  QueryObserver,
} from "@tanstack/query-core";
import { useMutation, useQuery, useSuspenseQuery } from "@tanstack/react-query";
import type { ReactiveControllerHost } from "lit";
import { createClient, type Status } from "@example/api";
import type { Project } from "@example/api/projects";
import type { Member } from "@example/api/projects/members";
import { createQueryOptions, type QueryHttpOptions } from "@example/api/query";

type Same<A, B> =
  (<T>() => T extends A ? 1 : 2) extends <T>() => T extends B ? 1 : 2
    ? true
    : false;
const same = <A, B>(_: Same<A, B>) => undefined;

const api = createClient({ baseUrl: "https://example.test" });
const { queries, mutations, keys } = createQueryOptions(api);
const client = new QueryClient();
const request: QueryHttpOptions = {
  timeoutMs: 3_000,
  headers: { "x-trace": "1" },
};

export async function core(): Promise<void> {
  const one = queries.projects.get({ projectId: 1 }, request);
  const fetched = await client.fetchQuery(one);
  same<typeof fetched, Project>(true);
  const fresh = await client.query({ ...one, staleTime: 60_000 });
  same<typeof fresh, Project>(true);
  const cached = client.getQueryData(one.queryKey);
  same<typeof cached, Project | undefined>(true);
  client.setQueryData(one.queryKey, (old) => old && { ...old, name: "new" });
  // @ts-expect-error The cache entry holds a project.
  client.setQueryData(one.queryKey, { ready: true });

  const observer = new QueryObserver(client, {
    ...queries.projects.listProjects({ archived: true }),
    staleTime: 60_000,
    select: (projects) => projects.length,
  });
  same<
    ReturnType<typeof observer.getCurrentResult>["data"],
    number | undefined
  >(true);
  const current = await client.fetchQuery(queries.projects.current());
  same<typeof current, Project | null>(true);
  const status = await client.fetchQuery(queries.status());
  same<typeof status, Status>(true);
  const members = await client.fetchQuery(
    queries.projects.members.listMembers({ projectId: 1, role: "owner" }),
  );
  same<typeof members, Member[]>(true);

  // @ts-expect-error A path parameter is required.
  queries.projects.get();
  const { signal } = new AbortController();
  // @ts-expect-error TanStack Query supplies the signal of a query.
  queries.projects.get({ projectId: 1 }, { signal });
  // @ts-expect-error Streams stay out of the query factories.
  void queries.projects.changes;
  // @ts-expect-error Downloads stay out of the query factories.
  void queries.projects.export;
  // @ts-expect-error A read without a result cannot be cached.
  void queries.projects.ping;
  // @ts-expect-error A POST is a mutation.
  void queries.projects.search;

  const rename = new MutationObserver(client, {
    ...mutations.projects.rename({ keepalive: true }),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.projects.all }),
  });
  const renamed = await rename.mutate({ projectId: 1, body: { name: "new" } });
  same<typeof renamed, Project>(true);
  // @ts-expect-error A mutation takes the input of its SDK method.
  await rename.mutate({ projectId: 1, name: "new" });
  await new MutationObserver(client, mutations.reset()).mutate();
  await new MutationObserver(client, mutations.projects.archive()).mutate({});
  const removed = await new MutationObserver(
    client,
    mutations.projects.remove(),
  ).mutate({ projectId: 1 });
  same<typeof removed, void>(true);

  await client.invalidateQueries({ queryKey: keys.projects.listProjects() });
  await client.invalidateQueries({
    queryKey: keys.projects.listProjects({ archived: true }),
    exact: true,
  });
  await client.invalidateQueries({ queryKey: keys.projects.get({}) });
  await client.invalidateQueries({ queryKey: keys.projects.members.all });
  await client.invalidateQueries({ queryKey: keys.status() });
  // @ts-expect-error A filter uses the fields of the operation's input.
  keys.projects.listProjects({ archive: true });
  // @ts-expect-error Only queries have keys.
  void keys.projects.rename;
}

export function react(): void {
  const list = useQuery({
    ...queries.projects.listProjects({ limit: 5 }),
    staleTime: 60_000,
  });
  same<typeof list.data, Project[] | undefined>(true);
  const one = useSuspenseQuery(queries.projects.get({ projectId: 1 }));
  same<typeof one.data, Project>(true);
  const count = useQuery({
    ...queries.projects.listProjects(),
    select: (projects) => projects.length,
  });
  same<typeof count.data, number | undefined>(true);
  const invite = useMutation({
    ...mutations.projects.members.invite(),
    onSuccess: (member) => same<typeof member, Member>(true),
  });
  invite.mutate({ projectId: 1, body: { userId: "ada" } });
  // @ts-expect-error The body is required.
  invite.mutate({ projectId: 1 });
  useMutation(mutations.projects.archive()).mutate();
  useMutation(mutations.reset()).mutate();
}

export function lit(host: ReactiveControllerHost): void {
  const list = createQueryController(host, () => ({
    ...queries.projects.listProjects({ limit: 5 }),
    staleTime: 60_000,
  }));
  const projects = list().data;
  same<typeof projects, Project[] | undefined>(true);
  const rename = createMutationController(host, () => ({
    ...mutations.projects.rename(),
    onSuccess: (project: Project) => void project,
  }));
  rename().mutate({ projectId: 1, body: { name: "new" } });
}
