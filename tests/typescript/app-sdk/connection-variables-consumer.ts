import { createClient, type WebSocketOptions } from "@example/api";

export async function useProjects(
  api: ReturnType<typeof createClient>,
  signal: AbortSignal,
) {
  await using project = await api.projects.connect(
    { projectId: "42" },
    { signal, reconnect: true },
  );
  const title: string = await project.rename({ title: "t" });
  // @ts-expect-error The connection needs its project.
  await api.projects.connect();
  // @ts-expect-error Calls run on the connection of one project.
  void api.projects.rename;
  // @ts-expect-error One client serves several projects.
  const websocket: WebSocketOptions = { projectId: "42" };
  return { title, websocket };
}
