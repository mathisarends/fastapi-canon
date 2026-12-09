import {
  createClient,
  problemCodes,
  RpcClientError,
  type Problem,
  type RpcConnectOptions,
  type RpcSession,
  type HttpProblem,
  type ProjectMissingProblem,
  type ProjectMissingProblemEmbedded,
  type CancelPayload,
  type Tick,
  type Project,
  type EventPayload,
} from "@example/api";
// @ts-expect-error JSON-RPC envelopes stay internal to the transport.
import type { ProjectsCancelRequest } from "@example/api";

export async function useApplication(
  api: ReturnType<typeof createClient>,
  signal: AbortSignal,
) {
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
  const session = await api.studio.clock.connect(
    { interval_ms: 200 },
    {
      signal,
      onTrack: ({ track }) => void track.kind,
      onMessage: { ticks: (tick: Tick) => void tick.lesson_count },
    },
  );
  const code: "project_missing" = problemCodes.projectMissing;
  await session.close();
  // @ts-expect-error The server expects a numeric project ID.
  api.projects.get({ project_id: "one" });
  // @ts-expect-error Path parameters use their declared wire name.
  api.projects.get({ projectId: 1 });
  return { events, code };
}

export async function useSession(
  api: ReturnType<typeof createClient>,
  options: RpcConnectOptions,
) {
  await using session: RpcSession = await api.connect(options);
  await session.projects.cancel({ project_id: 1 });
  const state: "connecting" | "connected" | "reconnecting" | "closed" =
    session.state;
  // @ts-expect-error A session only has the features that use RPC.
  void session.studio;
  return { state, closed: session.closed, lost: RpcClientError };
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
