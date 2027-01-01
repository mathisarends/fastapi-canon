import {
  IssueCode,
  ProblemCode,
  type Client,
  type ValidationIssue,
} from "@example/api";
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
    case ProblemCode.TASK_MISSING:
      return problem.taskId satisfies number;
    case ProblemCode.LOGIN_REQUIRED:
      return problem.status satisfies 401;
    case ProblemCode.VALIDATION_ERROR:
      return problem.issues[0]?.field satisfies "taskId" | null | undefined;
    // @ts-expect-error The get operation does not declare task_locked.
    case ProblemCode.TASK_LOCKED:
      return;
    default:
      return problem satisfies never;
  }
}

export const messages: Record<ProblemCode, string> = {
  internal_error: "Try again later",
  login_required: "Log in",
  task_locked: "Someone else is editing this task",
  task_missing: "Choose another task",
  validation_error: "Check your input",
};
// @ts-expect-error Every code needs a message.
export const incomplete: Record<ProblemCode, string> = { task_locked: "Locked" };

export function hint(issue: ValidationIssue): string {
  // @ts-expect-error Canon never reports this code.
  if (issue.code === "too_shrt") return "";
  return issue.code === IssueCode.TOO_SHORT ? "Too short" : issue.message;
}
