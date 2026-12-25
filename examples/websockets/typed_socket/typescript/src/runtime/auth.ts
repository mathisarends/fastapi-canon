export interface ClientConfig {
  baseUrl: string;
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
  ): void | false | Promise<void | false>;
}

const CARRIERS = {
  http: ["headers"],
  sse: ["headers"],
  websocket: ["query", "subprotocols"],
} as const;

export function sessionAuth(
  provider: ClientAuth | undefined,
  lifetime: AbortSignal,
) {
  let generation = 0;
  let refreshing: Promise<boolean> | undefined;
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
  async function expired(
    context: AuthContext,
    version: number,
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
  return {
    credentials: snapshot,
    renew: async (
      context: AuthContext,
      version = generation,
      confirmed = true,
    ) => {
      await expired(context, version, confirmed);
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
