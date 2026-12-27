import { Resource } from "./context.js";
import type * as Sse from "./transport/sse/index.js";
import { withStreamPromptErrors, withStreamRunEventsErrors } from "./errors.js";

export class Root extends Resource {
  /**
   * Stream Prompt
   *
   * SSE POST /v1/runs/{run_id}/events
   */
  readonly streamPrompt = withStreamPromptErrors((
    input: Sse.StreamPromptParams,
    options?: Sse.RequestOptions,
  ) => {
    return Resource.context(this).sse.streamPrompt(input, {
      ...options,
      signal: Resource.context(this).signal(options?.signal),
    });
  });

  /**
   * Stream Run Events
   *
   * SSE GET /v1/runs/{run_id}/events
   */
  readonly streamRunEvents = withStreamRunEventsErrors((
    input: Sse.StreamRunEventsParams,
    options?: Sse.RequestOptions,
  ) => {
    return Resource.context(this).sse.streamRunEvents(input, {
      ...options,
      signal: Resource.context(this).signal(options?.signal),
    });
  });
}
