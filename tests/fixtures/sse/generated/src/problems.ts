import type * as M from "./transport/contracts.ts";
import { acceptsInput, inputPath } from "./transport/fields.ts";
import {
  ApiError,
  ProblemError,
  problemFrom as carriedProblem,
  type IssueCode,
  type Problem,
  type ValidationIssue,
} from "./transport/problem.ts";

/** The declared problem types of each code. */
export interface ProblemByCode {
  internal_error: M.CanonInternalServerErrorEmbedded | M.InternalServerProblem;
  validation_error: M.RequestValidationProblem;
}

type InputSource = "body" | "query" | "path" | "header" | "cookie" | "params";
type InputFields = { [Source in InputSource]?: string };

interface RejectedInput<Source, Field> {
  readonly source: Source;
  /** The field in SDK spelling, or `null` without a single known field. */
  readonly field: Field | null;
  /** The segments of `field`, or the wire path inside `source` without one. */
  readonly path: readonly (string | number)[];
  readonly code: IssueCode;
  readonly message: string;
}

/** One rejected input. Check `source` and `field` to narrow the field name. */
export type InputIssue<Fields extends InputFields = Record<InputSource, string>> =
  | {
      [Source in keyof Fields & InputSource]: RejectedInput<
        Source,
        Fields[Source]
      >;
    }[keyof Fields & InputSource]
  | RejectedInput<Exclude<InputSource, keyof Fields> | null, never>;

/** The server rejected the inputs of a call. */
export interface ValidationProblem<
  Fields extends InputFields = Record<InputSource, string>,
> extends Problem {
  code: "validation_error";
  issues: readonly InputIssue<Fields>[];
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

export function forOperation<P extends Problem>(
  operation: string,
  ...matches: ((problem: Problem) => problem is P)[]
) {
  const problemFrom = (error: unknown): P | null => {
    const rejected = rejectedInputs(operation, error);
    if (rejected) return rejected as P;
    if (!(error instanceof ProblemError)) return null;
    const problem = carriedProblem(error);
    if (!problem) return null;
    for (const match of matches) {
      if (match(problem)) return problem;
    }
    return null;
  };

  return <Call extends (...args: never[]) => unknown>(call: Call) =>
    Object.assign(call, { problemFrom });
}

const sources: readonly unknown[] = [
  "body",
  "query",
  "path",
  "header",
  "cookie",
  "params",
] satisfies InputSource[];

function rejectedInputs(operation: string, error: unknown): Problem | null {
  if (
    !(error instanceof ApiError) ||
    error.code !== "validation_error" ||
    !error.issues.length ||
    !acceptsInput(operation)
  )
    return null;
  const problem =
    error instanceof ProblemError
      ? error.problem
      : { type: "about:blank", title: error.message, code: error.code };
  const issues = error.issues.map((issue) => rejectedInput(operation, issue));
  return { ...problem, issues };
}

function rejectedInput(operation: string, issue: ValidationIssue) {
  const { code, message } = issue;
  const [source, ...wirePath] = issue.path;
  if (!sources.includes(source))
    return { source: null, field: null, path: issue.path, code, message };
  const path = wirePath.length ? inputPath(operation, issue.path) : null;
  return path
    ? { source, field: path.slice(1).join("."), path: path.slice(1), code, message }
    : { source, field: null, path: wirePath, code, message };
}
