import type { Client } from "@example/api";
import type { DeleteProblem, GetProblem } from "@example/api/tasks";

export function handle(api: Client, error: unknown) {
  // @ts-expect-error Health has no declared problems.
  void api.health.problemFrom;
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
