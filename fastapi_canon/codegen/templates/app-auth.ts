import type { HttpConfig } from "./http.js";
import { ProblemError, TransportError } from "./problem.js";

export interface AuthContext {
  readonly transport: "http" | "sse" | "rpc";
  readonly url: URL;
  readonly signal: AbortSignal;
}

export interface AuthCredentials {
  readonly headers?: HeadersInit;
  readonly query?: Readonly<Record<string, string>>;
  readonly subprotocols?: readonly string[];
}

export interface ClientAuth {
  getCredentials?(
    context: AuthContext,
  ): AuthCredentials | Promise<AuthCredentials>;
  onCredentialsExpired?(context: AuthContext): void | Promise<void>;
  /** Allow one retry of an otherwise non-retried method for a specific endpoint. */
  allowWriteRetry?(context: AuthContext & { readonly method: string }): boolean;
}

const CARRIERS = {
  http: ["headers"],
  sse: ["headers"],
  rpc: ["query", "subprotocols"],
} as const;

export function sessionAuth(
  config: HttpConfig,
  provider: ClientAuth | undefined,
  lifetime: AbortSignal,
) {
  let generation = 0;
  let refreshing: Promise<void> | undefined;
  async function snapshot(context: AuthContext) {
    context.signal.throwIfAborted();
    if (refreshing) await untilAbort(refreshing, context.signal);
    const version = generation;
    const value: AuthCredentials = provider?.getCredentials
      ? await untilAbort(
          Promise.resolve(provider.getCredentials(context)),
          context.signal,
        )
      : {};
    const carriers: readonly string[] = CARRIERS[context.transport];
    for (const key of ["headers", "query", "subprotocols"] as const)
      if (value[key] !== undefined && !carriers.includes(key))
        throw new TypeError(
          `${context.transport} credentials cannot use ${key}; return ${carriers.join(" or ")}`,
        );
    return { value, version };
  }
  /** Resolves true once credentials newer than `version` are available. */
  async function expired(context: AuthContext, version: number) {
    if (!provider?.onCredentialsExpired) return false;
    if (version !== generation) return true;
    if (!refreshing) {
      const renew = provider.onCredentialsExpired.bind(provider);
      // A caller can cancel its wait while other operations finish the same refresh.
      refreshing = Promise.resolve()
        .then(() => renew({ ...context, signal: lifetime }))
        .then(() => {
          generation++;
        })
        .finally(() => {
          refreshing = undefined;
        });
    }
    await untilAbort(refreshing, context.signal);
    return true;
  }
  function fetchFor(transport: "http" | "sse"): typeof globalThis.fetch {
    const request = config.fetch ?? globalThis.fetch;
    const fetch: typeof globalThis.fetch = async (input, init) => {
      try {
        return await request(input, init);
      } catch (cause) {
        if (
          transport === "sse" ||
          init?.signal?.aborted ||
          cause instanceof TransportError ||
          cause instanceof ProblemError
        ) throw cause;
        throw new TransportError("HTTP request failed", { cause });
      }
    };
    if (!provider) return fetch;
    return async (input, init) => {
      const url = new URL(input instanceof Request ? input.url : input);
      const signal = init?.signal ?? lifetime;
      const context = { transport, url, signal };
      const send = async () => {
        const { value, version } = await snapshot(context);
        const headers = new Headers(value.headers);
        new Headers(init?.headers).forEach((value, key) =>
          headers.set(key, value),
        );
        if (init?.body instanceof FormData) headers.delete("Content-Type");
        return { response: await fetch(input, { ...init, headers }), version };
      };
      const { response, version } = await send();
      if (response.status !== 401) return response;
      let retry = false;
      try {
        const method = (init?.method ?? "GET").toUpperCase();
        retry =
          !(input instanceof Request) &&
          !(init?.body instanceof ReadableStream) &&
          (method === "GET" ||
            method === "HEAD" ||
            provider.allowWriteRetry?.({ ...context, method }) === true);
        if (!(await expired(context, version)) || !retry) return response;
      } catch (error) {
        if (!retry) return response;
        await response.body?.cancel();
        throw error;
      }
      await response.body?.cancel();
      return (await send()).response;
    };
  }
  return {
    credentials: snapshot,
    fetchFor,
    renew: async (context: AuthContext, version = generation) => {
      await expired(context, version);
    },
  };
}

function untilAbort<T>(pending: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const abort = () => reject(signal.reason);
    if (signal.aborted) abort();
    else signal.addEventListener("abort", abort, { once: true });
    pending
      .then(resolve, reject)
      .finally(() => signal.removeEventListener("abort", abort));
  });
}
