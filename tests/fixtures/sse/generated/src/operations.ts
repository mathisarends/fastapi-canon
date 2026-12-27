import { Resource } from "./context.js";
import type * as Sse from "./transport/sse/index.js";
import { withNestedEventsErrors } from "./errors.js";

export class Root extends Resource {
  /**
   * Nested Events
   *
   * SSE GET /nested/{item_id}
   */
  readonly nestedEvents = withNestedEventsErrors((
    input: Sse.NestedEventsParams,
    options?: Sse.RequestOptions,
  ) => {
    return Resource.context(this).sse.nestedEvents(input, {
      ...options,
      signal: Resource.context(this).signal(options?.signal),
    });
  });
}
