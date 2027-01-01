import {
  ApiError,
  createClient,
  ProblemCode,
  problemFrom,
  WebSocketConnectError,
  WebSocketRemoteError,
  type Problem,
  type ValidationProblem,
} from "@example/api";
import type {
  HttpProblem,
  ProjectMissingProblem,
  ProjectMissingProblemEmbedded,
  CancelField,
  CancelPayload,
  Project,
  EventPayload,
} from "@example/api/projects";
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
  api.projects.internal({ projectId: 1, xStreamTag: "test" });
  const project: Project = await api.projects.get(
    { projectId: 1, includeMembers: true },
    { signal },
  );
  const events: AsyncIterable<EventPayload> = api.projects.events(
    { projectId: project.id, xStreamTag: "test" },
    { signal },
  );
  // @ts-expect-error Streams bound opening and idle reads separately.
  api.projects.events({ projectId: 1, xStreamTag: "test" }, { timeoutMs: 1 });
  const params: CancelPayload = { projectId: project.id };
  await api.projects.cancel(params, { signal });
  const code: "project_missing" = ProblemCode.PROJECT_MISSING;
  const http: ProjectMissingProblem | ValidationProblem | null =
    api.projects.get.problemFrom(null);
  const ws:
    | ProjectMissingProblemEmbedded
    | ValidationProblem<{ params: CancelField }>
    | null = api.projects.cancel.problemFrom(null);
  const stream:
    | ProjectMissingProblem
    | ProjectMissingProblemEmbedded
    | ValidationProblem
    | null = api.projects.events.problemFrom(null);
  // @ts-expect-error The server expects a numeric project ID.
  api.projects.get({ projectId: "one" });
  // @ts-expect-error Wire names are not TypeScript options.
  api.projects.get({ project_id: 1 });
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
    case "validation_error":
      return { path: problem.issues[0]?.path };
    default: {
      const other: Problem | null | undefined = problem;
      if (other?.code === "from_another_service") return { other };
    }
  }
  const stop = error instanceof WebSocketConnectError && error.permanent;
  const rejected = error instanceof WebSocketRemoteError ? error.code : "";
  const failed: boolean = error instanceof ApiError;
  const renewal: "declined" | "rejected" | "renewed" | "failed" | undefined =
    error instanceof ApiError ? error.renewal : undefined;
  return { replacement, unknown, stop, rejected, failed, renewal };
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
