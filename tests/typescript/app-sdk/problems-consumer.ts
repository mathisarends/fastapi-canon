import {
  type Client,
  type HealthProblem,
} from "@example/api";

import type { DeleteProblem, GetProblem } from "@example/api/tasks";

declare const health: HealthProblem;
health satisfies never;

export function handle(api: Client, error: unknown) {
  const empty: null = api.health.problemFrom(error);
  const problem = api.tasks.get.problemFrom(error);
  const get: GetProblem | null = problem;
  const deletion: DeleteProblem | null =
    api.tasks.delete.problemFrom(error);
  if (deletion?.code === "task_locked") {
    // @ts-expect-error The get operation does not declare task_locked.
    const leaked: GetProblem = deletion;
    return deletion.status satisfies 409;
  }
  if (!problem) throw error;
  switch (problem.code) {
    case "task_missing":
      return problem.taskId satisfies number;
    case "login_required":
      return problem.status satisfies 401;
    default:
      return problem satisfies never;
  }
}
