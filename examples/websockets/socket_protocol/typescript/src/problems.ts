import { problemFrom as carriedProblem, type Problem } from "./runtime/problem.js";

/** The declared problem types of each code. */
export interface ProblemByCode {
}

/** Keeps undeclared codes distinct, so that comparing with a declared one narrows. */
declare enum UndeclaredCode {
  Code = "",
}

type AnyProblem =
  | ProblemByCode[keyof ProblemByCode]
  | (Problem & { code: UndeclaredCode });

/** Return the Problem an error carries, or `null` for unrelated failures.
 * Pass a declared `code` to receive only that problem with its extensions.
 */
export function problemFrom(error: unknown): AnyProblem | null;
export function problemFrom<Code extends keyof ProblemByCode>(
  error: unknown,
  code: Code,
): ProblemByCode[Code] | null;
export function problemFrom(error: unknown, code?: string): Problem | null {
  const problem = carriedProblem(error);
  return code === undefined || problem?.code === code ? problem : null;
}
