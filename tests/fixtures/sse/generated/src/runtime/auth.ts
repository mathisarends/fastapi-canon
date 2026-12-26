import { ApiError, TransportError } from "./problem.js";

export interface ClientConfig {
  baseUrl: string;
  headers?: HeadersInit;
  credentials?: RequestCredentials;
  fetch?: typeof globalThis.fetch;
}

export interface AuthContext {
  readonly transport: "http" | "sse" | "websocket";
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
  /**
   * Renew the credentials, or return `false` to report the original 401.
   * `confirmed` is false when a WebSocket handshake failed without a visible
   * status. The credentials may have expired, or the server may be down.
   */
  onCredentialsExpired?(
    context: AuthContext & { readonly confirmed: boolean },
  ): void | boolean | Promise<void | boolean>;
  /** Allow one retry of an otherwise non-retried method for a specific endpoint. */
  allowWriteRetry?(context: AuthContext & { readonly method: string }): boolean;
}

const CARRIERS = {
  http: ["headers"],
  sse: ["headers"],
  websocket: ["query", "subprotocols"],
} as const;

export function sessionAuth(
  config: ClientConfig,
  provider: ClientAuth | undefined,
  lifetime: AbortSignal,
) {
  let generation = 0;
  let refreshing: Promise<boolean> | undefined;
  async function snapshot(context: AuthContext) {
    context.signal.throwIfAborted();
    if (refreshing && context.transport !== "http")
      await untilAbort(refreshing, context.signal);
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
  async function expired(
    context: AuthContext,
    version = generation,
    confirmed = true,
  ) {
    if (!provider?.onCredentialsExpired) return false;
    while (version === generation) {
      const own = !refreshing;
      if (!refreshing) {
        const renew = provider.onCredentialsExpired.bind(provider);
        // A caller can cancel its wait while other operations finish the same refresh.
        refreshing = Promise.resolve()
          .then(() => renew({ ...context, signal: lifetime, confirmed }))
          .then((renewed) => {
            if (renewed === false) return false;
            generation++;
            return true;
          })
          .finally(() => {
            refreshing = undefined;
          });
      }
      // A refresh declined for another request does not decide this one.
      if (!(await untilAbort(refreshing, context.signal)) && own) return false;
    }
    return true;
  }
  function fetchFor(
    transport: "http" | "sse",
    request = config.fetch ?? globalThis.fetch,
  ): typeof globalThis.fetch {
    const fetch: typeof globalThis.fetch = async (input, init) => {
      try {
        return await request(input, init);
      } catch (cause) {
        if (
          transport === "sse" ||
          init?.signal?.aborted ||
          cause instanceof ApiError
        ) throw cause;
        throw new TransportError("HTTP request failed", { cause });
      }
    };
    if (!provider) return fetch;
    return async (input, init) => {
      const url = new URL(input instanceof Request ? input.url : input);
      const signal = init?.signal ?? lifetime;
      const context = { transport, url, signal };
      // The refresh callback can itself await an HTTP operation on this client.
      const duringRefresh = transport === "http" && refreshing !== undefined;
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
      if (response.status !== 401 || duringRefresh) return response;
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
    renew: expired,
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
