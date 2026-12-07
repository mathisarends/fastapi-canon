import {
  createClient,
  problemCodes,
  type Project,
  type ProjectEvent,
} from "@example/api";

export async function useApplication(
  api: ReturnType<typeof createClient>,
  signal: AbortSignal,
) {
  const project: Project = await api.projects.get({ projectId: 1 }, { signal });
  const events: AsyncIterable<ProjectEvent> = api.projects.events(
    { projectId: project.id },
    { signal },
  );
  await api.projects.cancel({ project_id: project.id }, { signal });
  const session = await api.studio.clock.connect(
    { intervalMs: 200 },
    { signal, onTrack: ({ track }) => void track.kind },
  );
  const code: "project_missing" = problemCodes.projectMissing;
  await session.close();
  // @ts-expect-error The server expects a numeric project ID.
  api.projects.get({ projectId: "one" });
  return { events, code };
}
