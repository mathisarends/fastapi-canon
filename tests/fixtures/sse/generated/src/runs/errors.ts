import { forOperation } from "../problems.ts";
import type { ValidationProblem } from "../problems.ts";

export type EventsProblem = ValidationProblem<{ query: "fail" }>;
export const withEventsErrors = forOperation<EventsProblem>("sse:runs.events");
