import {
  createClient,
  type ProjectsClient,
} from "./dist/web/src/index.js";

/** Share a client across calls for one signed-in user. */
export function projectsClient(
  baseUrl: string,
  refreshSession: (signal: AbortSignal) => Promise<void>,
): ProjectsClient {
  return createClient({
    baseUrl,
    credentials: "include",
    auth: {
      onCredentialsExpired: ({ signal }) => refreshSession(signal),
    },
  });
}

export async function readEvents(
  client: ProjectsClient,
  projectId: number,
  signal?: AbortSignal,
): Promise<number[]> {
  const values: number[] = [];
  for await (const event of client.projects.events({ projectId }, { signal })) {
    values.push(event.sequence);
  }
  return values;
}
