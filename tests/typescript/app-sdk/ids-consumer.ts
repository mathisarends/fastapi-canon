import { createClient, TaskId, TeamKey, TraceId, UserId } from "@example/api";
import type { TaskId as ModelId } from "@example/api/models";

export async function read(
  api: ReturnType<typeof createClient>,
  params: { taskId?: string },
) {
  const id: ModelId = TaskId.parse(params.taskId);
  const task = await api.tasks.get({
    taskId: id,
    group: TeamKey.parse("team"),
    traceId: TraceId.parse("4b886cb2-ec03-47da-9c60-29608ec166bd"),
  });
  const user = task.owner;
  const team: TeamKey = TeamKey.parse("team");
  // @ts-expect-error String and UUID identifiers are distinct.
  await api.tasks.get({ taskId: task.id, traceId: team });
  await api.tasks.get({ taskId: task.id });
  await api.tasks.get({ taskId: task.id, ownerId: user.id });
  // @ts-expect-error A UserId cannot identify a task.
  await api.tasks.get({ taskId: user.id });
  // @ts-expect-error A raw number needs parsing.
  await api.tasks.get({ taskId: 1 });
  // @ts-expect-error The owner query parameter requires a UserId.
  await api.tasks.get({ taskId: task.id, ownerId: task.id });
  // @ts-expect-error Nested input fields retain their brands.
  await api.tasks.save({ body: { ...task, related: [user.id] } });
  const saved = await api.tasks.save({ body: { ...task, priorityId: 2 } });
  const ownerId: UserId = saved.ownerId;
  const parent: TaskId | undefined = saved.parent?.id;
  const related: TaskId | null | undefined = saved.related[0];
  const teams: Record<string, TeamKey> = saved.teams;
  const recent: TaskId[] = await api.tasks.recent();
  const assignment = await api.tasks.assign({ body: { assignTo: ownerId } });
  const assigned: UserId = assignment.assignedTo;
  return { assigned, parent, related, teams, recent };
}
