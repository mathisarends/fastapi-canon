import { Resource } from "../context.js";
import type * as Sse from "../runtime/sse/index.js";

export class Api extends Resource {
  /**
   * Stream Prompt
   *
   * SSE POST /v1/runs/{run_id}/events
   */
  streamPrompt(input: Sse.StreamPromptParams, options?: Sse.RequestOptions) {
    return Resource.context(this).sse.streamPrompt(input, {
      ...options,
      signal: Resource.context(this).signal(options?.signal),
    });
  }

  /**
   * Stream Run Events
   *
   * SSE GET /v1/runs/{run_id}/events
   */
  streamRunEvents(
    input: Sse.StreamRunEventsParams,
    options?: Sse.RequestOptions,
  ) {
    return Resource.context(this).sse.streamRunEvents(input, {
      ...options,
      signal: Resource.context(this).signal(options?.signal),
    });
  }
}
