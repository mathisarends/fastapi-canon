import { forOperation } from "./problems.ts";
import type { ValidationProblem } from "./problems.ts";

export type NestedEventsProblem =
  | ValidationProblem<{ path: "itemId"; query: "labels" | `labels.${number}`; header: "xTrace" }>;
export const withNestedEventsErrors = forOperation<NestedEventsProblem>("sse:nested_events");
