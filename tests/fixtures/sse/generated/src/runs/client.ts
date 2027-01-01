import { Resource } from "../context.ts";
import type * as Sse from "../transport/sse/index.ts";
import { withEventsErrors } from "./errors.ts";

export class RunsClient extends Resource {
  /**
   * End
   *
   * SSE GET /end
   */
  readonly end = (options?: Sse.RequestOptions) => {
    return Resource.context(this).sse.runs.end({
      ...options,
      signal: Resource.context(this).signal(options?.signal),
    });
  };

  /**
   * Events
   *
   * SSE GET /updates
   */
  readonly events = withEventsErrors((
    input: Sse.RunsEventsParams = {},
    options?: Sse.RequestOptions,
  ) => {
    return Resource.context(this).sse.runs.events(input, {
      ...options,
      signal: Resource.context(this).signal(options?.signal),
    });
  });
}
