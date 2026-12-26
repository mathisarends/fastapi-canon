import { Resource } from "../context.js";
import { operations } from "../problems.js";
import type * as Sse from "../runtime/sse/index.js";

export class Api extends Resource {
  /**
   * Stream Prompt
   *
   * SSE POST /v1/runs/{run_id}/events
   */
  readonly streamPrompt = Object.assign((
    input: Sse.StreamPromptParams,
    options?: Sse.RequestOptions,
  ) => {
    return Resource.context(this).sse.streamPrompt(input, {
      ...options,
      signal: Resource.context(this).signal(options?.signal),
    });
  }, { problemFrom: operations.StreamPromptProblem });

  /**
   * Stream Run Events
   *
   * SSE GET /v1/runs/{run_id}/events
   */
  readonly streamRunEvents = Object.assign((
    input: Sse.StreamRunEventsParams,
    options?: Sse.RequestOptions,
  ) => {
    return Resource.context(this).sse.streamRunEvents(input, {
      ...options,
      signal: Resource.context(this).signal(options?.signal),
    });
  }, { problemFrom: operations.StreamRunEventsProblem });
}
