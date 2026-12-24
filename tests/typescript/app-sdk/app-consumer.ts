import {
  ClientError,
  createClient,
  problemCodes,
  problemFrom,
  WebSocketConnectError,
  WebSocketRemoteError,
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

export function readFailure(error: unknown) {
  const missing = problemFrom(error, "project_missing");
  const replacement: string | null | undefined = missing?.replacement;
  const problem = problemFrom(error);
  const generic: Problem | null = problem;
  // @ts-expect-error Only a declared code narrows the problem.
  problemFrom(error, "undeclared");
  // @ts-expect-error Extensions of an unnarrowed problem are unknown.
  const unknown: string | null | undefined = generic?.replacement;
  switch (problem?.code) {
    case "project_missing": {
      const narrowed: string | null | undefined = problem.replacement;
      return { narrowed };
    }
    case "request_validation_error":
      return { pointer: problem.errors[0]?.pointer };
    default: {
      const other: Problem | null | undefined = problem;
      if (other?.code === "from_another_service") return { other };
    }
  }
  const stop = error instanceof WebSocketConnectError && error.permanent;
  const rejected = error instanceof WebSocketRemoteError ? error.code : "";
  const failed: boolean = error instanceof ClientError;
  return { replacement, unknown, stop, rejected, failed };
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
