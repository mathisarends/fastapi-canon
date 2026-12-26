import type { createClient } from "../client.js";
import { TransportError } from "./problem.js";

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
   * Call the API through `client`. Its calls neither wait for this renewal nor
   * start another, and it closes when the callback ends. Calls on any other
   * client wait for the renewal to finish.
   * `confirmed` is false when a WebSocket handshake failed without a visible
   * status. The credentials may have expired, or the server may be down.
   */
  onCredentialsExpired?(
    context: AuthContext & {
      readonly client: ReturnType<typeof createClient>;
      readonly confirmed: boolean;
    },
  ): void | boolean | Promise<void | boolean>;
  /**
   * Limit for each renewal, 30 seconds by default. Every call that waits for
   * it then fails with a `TransportError`, and a later 401 can renew again.
   * `null` removes it, for example while the user signs in again.
   * A callback that calls the outer client then waits for itself forever.
   */
  readonly renewalTimeoutMs?: number | null;
}

const RENEWAL_TIMEOUT = "credentials_renewal_timeout";

const CARRIERS = {
  http: ["headers"],
  sse: ["headers"],
  websocket: ["query", "subprotocols"],
} as const;

export function sessionAuth(
  provider: ClientAuth | undefined,
  lifetime: AbortSignal,
  renewalClient: () => ReturnType<typeof createClient>,
) {
  const renewalTimeoutMs =
    provider?.renewalTimeoutMs === undefined
      ? 30_000
      : provider.renewalTimeoutMs;
  if (
    renewalTimeoutMs !== null &&
    !(renewalTimeoutMs > 0 && renewalTimeoutMs <= 2_147_483_647)
  )
    throw new RangeError(
      "renewalTimeoutMs must be a positive timer duration or null",
    );
  let generation = 0;
  let refreshing: Promise<boolean> | undefined;
  let renewalSignal: AbortSignal | undefined;
  let invoking = false;
  /** Returns the error of a failed renewal, whose credentials stay in use. */
  async function settled(signal: AbortSignal) {
    let failure: { readonly error: unknown } | undefined;
    while (refreshing) {
      failure = undefined;
      try {
        await untilAbort(refreshing, signal);
      } catch (error) {
        signal.throwIfAborted();
        if (timedOut(error)) throw error;
        failure = { error };
      }
    }
    return failure;
  }
  async function snapshot(context: AuthContext) {
    context.signal.throwIfAborted();
    let failure = await settled(context.signal);
    let version: number;
    let value: AuthCredentials;
    for (;;) {
      version = generation;
      value = provider?.getCredentials
        ? await untilAbort(
            Promise.resolve(provider.getCredentials(context)),
            context.signal,
          )
        : {};
      // A renewal that started or finished meanwhile replaces what was just read.
      if (!refreshing && version === generation) break;
      failure = await settled(context.signal);
    }
    // Only HTTP responses can carry the failure. A handshake would renew again.
    if (failure && context.transport !== "http" && context.transport !== "sse")
      throw failure.error;
    const carriers: readonly string[] = CARRIERS[context.transport];
    for (const key of ["headers", "query", "subprotocols"] as const)
      if (value[key] !== undefined && !carriers.includes(key))
        throw new TypeError(
          `${context.transport} credentials cannot use ${key}; return ${carriers.join(" or ")}`,
        );
    return { value, version, failure };
  }
  async function renew(context: AuthContext, confirmed: boolean) {
    lifetime.throwIfAborted();
    const client = renewalClient();
    const end = () => void client.close().catch(() => {});
    lifetime.addEventListener("abort", end, { once: true });
    const limit = new AbortController();
    const signal = AbortSignal.any([lifetime, limit.signal]);
    renewalSignal = signal;
    const timer =
      renewalTimeoutMs === null
        ? undefined
        : setTimeout(
            () =>
              limit.abort(
                new TransportError(
                  `The credential renewal did not finish within ${renewalTimeoutMs} ms. ` +
                    "Inside onCredentialsExpired, call the client it receives.",
                  { code: RENEWAL_TIMEOUT },
                ),
              ),
            renewalTimeoutMs,
          );
    try {
      invoking = true;
      let renewal: ReturnType<NonNullable<ClientAuth["onCredentialsExpired"]>>;
      try {
        renewal = provider?.onCredentialsExpired?.({
          ...context,
          client,
          signal,
          confirmed,
        });
      } finally {
        invoking = false;
      }
      // A callback that ignores its signal must not block later renewals.
      return await untilAbort(Promise.resolve(renewal), signal);
    } finally {
      clearTimeout(timer);
      lifetime.removeEventListener("abort", end);
      end();
    }
  }
  /** Rejects calls that would wait for the renewal they are part of. */
  function checkCaller(signal?: AbortSignal) {
    if (invoking || (signal && signal === renewalSignal))
      throw new TypeError(
        "Inside onCredentialsExpired, call the client it receives",
      );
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
        // A caller can cancel its wait while other operations finish the same refresh.
        refreshing = Promise.resolve()
          .then(() => renew(context, confirmed))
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
    renew: expired,
    checkCaller,
  };
}

function timedOut(error: unknown): boolean {
  return error instanceof TransportError && error.code === RENEWAL_TIMEOUT;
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
