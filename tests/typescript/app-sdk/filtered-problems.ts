import type { Client } from "@example/api";
import type { FindProblem } from "@example/api/records";
// @ts-expect-error The operation has been renamed.
import type { ProjectsGetProblem } from "@example/api";
// @ts-expect-error The stream has been filtered out.
import type { ProjectsEventsProblem } from "@example/api";

export function read(api: Client, error: unknown): FindProblem | null {
  return api.records.find.problemFrom(error);
}
