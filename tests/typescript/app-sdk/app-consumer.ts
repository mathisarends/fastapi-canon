import {
  createClient,
  problemCodes,
  type Problem,
  type HttpProblem,
  type ProjectMissingProblem,
  type ProjectMissingProblemEmbedded,
  type CancelPayload,
  type Project,
  type EventPayload,
} from "@example/api";
// @ts-expect-error JSON-RPC envelopes stay internal to the transport.
import type { ProjectsCancelRequest } from "@example/api";

export async function useApplication(
  api: ReturnType<typeof createClient>,
  signal: AbortSignal,
) {
  const cookies = createClient({
    baseUrl: "/",
    credentials: "include",
    auth: { onCredentialsExpired: async () => {} },
  });
  await cookies.close();
  // @ts-expect-error The selected tags exclude private streams.
  api.projects.internal({ project_id: 1, "X-Stream-Tag": "test" });
  const project: Project = await api.projects.get(
    { project_id: 1 },
    { signal },
  );
  const events: AsyncIterable<EventPayload> = api.projects.events(
    { project_id: project.id, "X-Stream-Tag": "test" },
    { signal },
  );
  const params: CancelPayload = { project_id: project.id };
  await api.projects.cancel(params, { signal });
  const code: "project_missing" = problemCodes.projectMissing;
  // @ts-expect-error The server expects a numeric project ID.
  api.projects.get({ project_id: "one" });
  // @ts-expect-error Path parameters use their declared wire name.
  api.projects.get({ projectId: 1 });
  return { events, code };
}

export function checkProblems(
  problem: Problem,
  http: ProjectMissingProblem,
  embedded: ProjectMissingProblemEmbedded,
) {
  const full: HttpProblem = http;
  const code: typeof http.code = embedded.code;
  // @ts-expect-error HTTP problems require a status.
  const missingStatus: HttpProblem = problem;
  // @ts-expect-error Embedded problems omit the HTTP response status.
  const wrongWire: ProjectMissingProblemEmbedded = http;
  return { full, code, missingStatus, wrongWire };
}
