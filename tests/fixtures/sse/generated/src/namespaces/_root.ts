import { Resource } from "../context.js";
import type * as Sse from "../runtime/sse/index.js";

export class Api extends Resource {
  /**
   * Nested Events
   *
   * SSE GET /nested/{item_id}
   */
  nestedEvents(input: Sse.NestedEventsParams, options?: Sse.RequestOptions) {
    return Resource.context(this).sse.nestedEvents(input, {
      ...options,
      signal: Resource.context(this).signal(options?.signal),
    });
  }
}
