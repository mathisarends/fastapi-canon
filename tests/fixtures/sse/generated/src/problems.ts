import type * as M from "./transport/contracts.ts";
import {
  problemFrom as carriedProblem,
  type Problem,
} from "./transport/problem.ts";

/** The declared problem types of each code. */
export interface ProblemByCode {
  internal_error: M.CanonInternalServerErrorEmbedded | M.InternalServerProblem;
  validation_error: M.RequestValidationProblem;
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
  switch (problem.code) {
    case "internal_error":
      return isCanonInternalServerErrorEmbedded(problem) || isInternalServerProblem(problem) ? problem : null;
    case "validation_error":
      return isRequestValidationProblem(problem) ? problem : null;
  }
  return problem;
}

export function isCanonInternalServerErrorEmbedded(p: Problem): p is M.CanonInternalServerErrorEmbedded {
  return p.code === "internal_error" &&
    p.type === "urn:fastapi-canon:problem/internal_error" &&
    p.status === undefined;
}

export function isInternalServerProblem(p: Problem): p is M.InternalServerProblem {
  return p.code === "internal_error" &&
    p.type === "urn:fastapi-canon:problem/internal_error" &&
    p.status === 500;
}

export function isRequestValidationProblem(p: Problem): p is M.RequestValidationProblem {
  return p.code === "validation_error" &&
    p.type === "urn:fastapi-canon:problem/validation_error" &&
    Object.hasOwn(p, "issues") &&
    p.status === 422;
}
