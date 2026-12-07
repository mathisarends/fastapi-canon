import type { HttpConfig } from "./http.js";

export interface AuthContext {
  readonly transport: "http" | "sse" | "rpc" | "webrtc";
  readonly url: URL;
  readonly signal: AbortSignal;
}

export interface AuthCredentials {
  readonly headers?: HeadersInit;
  readonly query?: Readonly<Record<string, string>>;
  readonly subprotocols?: readonly string[];
}

export interface ClientAuth {
  getCredentials(
    context: AuthContext,
  ): AuthCredentials | Promise<AuthCredentials>;
  onCredentialsExpired?(context: AuthContext): void | Promise<void>;
}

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
    const value: AuthCredentials = provider
      ? await untilAbort(
          Promise.resolve(provider.getCredentials(context)),
          context.signal,
        )
      : {};
    return { value, version };
  }
  async function expired(context: AuthContext, version: number) {
    if (!provider?.onCredentialsExpired || version !== generation) return;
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
  }
  function fetchFor(transport: "http" | "sse"): typeof globalThis.fetch {
    const fetch = config.fetch ?? globalThis.fetch;
    if (!provider) return fetch;
    return async (input, init) => {
      const url = new URL(input instanceof Request ? input.url : input);
      const signal = init?.signal ?? lifetime;
      const context = { transport, url, signal };
      const { value, version } = await snapshot(context);
      const headers = new Headers(value.headers);
      new Headers(init?.headers).forEach((value, key) =>
        headers.set(key, value),
      );
      if (init?.body instanceof FormData) headers.delete("Content-Type");
      const response = await fetch(input, { ...init, headers });
      if (response.status === 401) {
        try {
          await expired(context, version);
        } catch (error) {
          await response.body?.cancel();
          throw error;
        }
      }
      return response;
    };
  }
  return {
    credentials: async (context: AuthContext) =>
      (await snapshot(context)).value,
    fetchFor,
    renew: (context: AuthContext) => expired(context, generation),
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
