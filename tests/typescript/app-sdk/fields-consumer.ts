import { createClient, problemFrom } from "@example/api";
import type { ProjectInfo } from "@example/api/projects";

export async function example(
  api: ReturnType<typeof createClient>,
  projectInfo: ProjectInfo,
) {
  const saved = await api.projects.save({ body: projectInfo });
  const reply = await api.projects.memberTools.mirrorInfo(saved);
  for (const member of reply.memberList) {
    const url: string = member.avatarUrl;
    const enabled: boolean = member._2faEnabled;
    const label: string = member._toString;
    console.log(url, enabled, label);
  }
  const größe: number = reply.größe;
  const unit: string = reply.maßEinheit;
  const length: number = reply.längeInCm;
  console.log(größe, unit, length);
  // @ts-expect-error The public model only exposes camelCase.
  void reply.project_id;
  // @ts-expect-error The WebSocket argument also uses camelCase.
  await api.projects.memberTools.mirrorInfo({ ...saved, project_id: 1 });
  for await (const event of api.projects.events({ body: reply })) {
    const member: string | undefined = event.byName["external_key"]?.screenName;
    console.log(member);
  }
  await using changes = await api.projects.changes(projectInfo);
  for await (const value of changes) console.log(value.memberList[0]?.memberId);
  await using socket = await api.projects.echo({ roomId: "a" });
  await socket.send(saved);
  const echoed: ProjectInfo = await socket.receive();
  return echoed.activeMember?.screenName;
}

export function replacement(error: unknown) {
  const id: number | undefined = problemFrom(
    error,
    "project_gone",
  )?.replacementId;
  return id;
}
