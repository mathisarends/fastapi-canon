import type { DataTag } from "@tanstack/query-core";
import type { HttpOptions } from "./http.ts";

/** Request options for a query. TanStack Query supplies the signal. */
export type QueryHttpOptions = Omit<HttpOptions, "signal">;

/** Options to spread into a query observer or pass to the query client. */
export interface QueryOptions<Data> {
  queryKey: DataTag<readonly unknown[], Data>;
  queryFn: (context: { signal: AbortSignal }) => Promise<Data>;
}

export function query<Data>(
  key: readonly unknown[],
  request: (signal: AbortSignal) => Promise<Data>,
): QueryOptions<Data> {
  return {
    queryKey: key as QueryOptions<Data>["queryKey"],
    queryFn: ({ signal }) => request(signal),
  };
}

/** The key of an operation, narrowed to inputs that contain `filter`. */
export function key(
  path: readonly string[],
  filter?: object,
): readonly unknown[] {
  return filter === undefined ? path : [...path, filter];
}
