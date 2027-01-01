import { forOperation } from "./problems.ts";
import type { ValidationProblem } from "./problems.ts";

export type StreamPromptField = "prompt";

export type StreamPromptProblem = ValidationProblem<{ body: StreamPromptField; path: "runId" }>;
export const withStreamPromptErrors = forOperation<StreamPromptProblem>("sse:stream_prompt");

export type StreamRunEventsProblem = ValidationProblem<{ path: "runId"; query: "delay" }>;
export const withStreamRunEventsErrors = forOperation<StreamRunEventsProblem>("sse:stream_run_events");
