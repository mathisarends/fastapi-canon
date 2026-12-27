import { createClient } from "@example/api";
import type { Layout } from "@example/api/board";
import type { Mode, Theme } from "@example/api/tasks";

const api = createClient({ baseUrl: "/" });

type Task = Parameters<typeof api.tasks.details>[0];

export function use(task: Task, mode: Mode, theme: Theme, layout: Layout) {
  void api.tasks.preview({ ...task, mode, theme });
  void api.tasks.chat({ ...task, mode, theme });
  const url: string = api.tasks.chatUrl({ ...task, mode, theme });
  // @ts-expect-error A URL variable keeps its declared type.
  void api.tasks.preview({ ...task, taskId: "4" });
  // @ts-expect-error A socket URL checks its variables.
  api.tasks.chatUrl({ ...task, mode: "tall" });
  void api.board.connect({ projectId: 7, layout });
  void api.projects.connect({ ...task, projectId: 42 });
  // @ts-expect-error A connection variable keeps its declared type.
  void api.projects.connect({ ...task, projectId: "42" });
  return url;
}
