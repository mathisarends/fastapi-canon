import { createClient } from "@example/api";
import { TaskId, TeamKey, TraceId, UserId } from "@example/api/tasks";
import type { TaskId as ModelId } from "@example/api/tasks";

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
  const page = await api.tasks.page();
  const entries: { id: TaskId }[] = page.items;
  entries.push(await api.tasks.latest());
  const assignment = await api.tasks.assign({ body: { assignTo: ownerId } });
  const assigned: UserId = assignment.assignedTo;
  const link = await api.tasks.link({
    body: { taskId: task.id, owners: [ownerId, null] },
  });
  // @ts-expect-error Dataclass fields distinguish task and owner IDs.
  await api.tasks.link({ body: { taskId: ownerId, owners: [] } });
  const selected: TaskId = await api.tasks.select({
    taskId: link.taskId,
    team,
  });
  await api.tasks.follow({ link });
  // @ts-expect-error Nested dataclass IDs are checked on WebSocket calls.
  await api.tasks.follow({ link: { ...link, taskId: ownerId } });
  // @ts-expect-error A WebSocket method requires a parsed task ID.
  await api.tasks.select({ taskId: 42 });
  // @ts-expect-error A raw string is not a TeamKey.
  await api.tasks.select({ taskId: selected, team: "team" });
  // @ts-expect-error A WebSocket method rejects an unrelated ID.
  await api.tasks.select({ taskId: user.id });
  await api.tasks.get({ taskId: selected });
  const owners: (UserId | null)[] = await api.tasks.owners();
  await using changes = await api.tasks.changes({ taskId: selected });
  for await (const taskId of changes) await api.tasks.get({ taskId });
  await using watch = await api.tasks.watch({ taskId: selected });
  // @ts-expect-error Socket path inputs require task IDs.
  await api.tasks.watch({ taskId: user.id });
  // @ts-expect-error Socket messages retain nested owner IDs.
  await watch.send({ taskId: selected, owners: [selected] });
  await watch.send({ taskId: selected, owners });
  const watched: UserId = (await watch.receive()).id;
  await using echo = await api.tasks.echo();
  // @ts-expect-error The socket takes a task ID.
  await echo.send(watched);
  await echo.send(selected);
  await api.tasks.get({ taskId: await echo.receive() });
  return { assigned, parent, related, teams, recent };
}
