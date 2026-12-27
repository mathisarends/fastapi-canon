import { forOperation } from "./problems.js";

export type StreamPromptProblem = never;
export const withStreamPromptErrors = forOperation<StreamPromptProblem>();

export type StreamRunEventsProblem = never;
export const withStreamRunEventsErrors = forOperation<StreamRunEventsProblem>();
