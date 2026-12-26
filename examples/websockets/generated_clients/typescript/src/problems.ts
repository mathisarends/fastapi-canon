import {
  ProblemError,
  problemFrom as carriedProblem,
  type Problem,
} from "./runtime/problem.js";

/** The declared problem types of each code. */
export interface ProblemByCode {
}

/** Keeps undeclared codes distinct, so that comparing with a declared one narrows. */
declare enum UndeclaredCode {
  Code = "",
}

type Carried =
  | ProblemByCode[keyof ProblemByCode]
  | (Problem & { code: UndeclaredCode });

/** Return the Problem an error carries, or `null` for unrelated failures.
 * Pass a declared `code` to receive only that problem with its extensions.
 */
export function problemFrom(error: unknown): Carried | null;
export function problemFrom<Code extends keyof ProblemByCode>(
  error: unknown,
  code: Code,
): ProblemByCode[Code] | null;
export function problemFrom(error: unknown, code?: string): Problem | null {
  const problem = carriedProblem(error);
  if (!problem || (code !== undefined && problem.code !== code)) return null;
  return problem;
}

function forOperation<P extends Problem>(
  ...matches: ((problem: Problem) => problem is P)[]
) {
  return (error: unknown): P | null => {
    if (!(error instanceof ProblemError)) return null;
    const problem = carriedProblem(error);
    if (!problem) return null;
    for (const match of matches) {
      if (match(problem)) return problem;
    }
    return null;
  };
}

export type BrowserScreencastStartProblem = never;
export type BrowserTabsOpenProblem = never;
export type TasksCreateProblem = never;
export type TasksDeleteProblem = never;
export type TasksListProblem = never;
export type TasksUpdatedProblem = never;

export const operations = {
  BrowserScreencastStartProblem: forOperation<BrowserScreencastStartProblem>(),
  BrowserTabsOpenProblem: forOperation<BrowserTabsOpenProblem>(),
  TasksCreateProblem: forOperation<TasksCreateProblem>(),
  TasksDeleteProblem: forOperation<TasksDeleteProblem>(),
  TasksListProblem: forOperation<TasksListProblem>(),
  TasksUpdatedProblem: forOperation<TasksUpdatedProblem>(),
};
