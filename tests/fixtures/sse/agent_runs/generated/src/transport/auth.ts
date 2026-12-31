import type { createClient } from "../client.ts";
import { expireAfter, renewals } from "./http-errors.ts";
import { ApiError, TransportError, renewalFailure } from "./problem.ts";

export interface ClientConfig {
  baseUrl: string;
  headers?: HeadersInit;
  credentials?: RequestCredentials;
  fetch?: typeof globalThis.fetch;
  /**
   * Limit for each HTTP call, including its body, and for opening each event
   * or download stream. There is no limit by default.
   */
  timeoutMs?: number | null;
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
   * Return `false` to decline this request. Let renewal errors propagate.
   * Only a 401 from renewal sets `error.renewal` to `"rejected"`.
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
  renewalClient: () => ReturnType<typeof createClient>,
) {
  // Validates the default before the first call needs it.
  expireAfter(config.timeoutMs, () => {})();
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
  async function settled(signal: AbortSignal) {
    let denial: ApiError | undefined;
    while (refreshing) {
      denial = undefined;
      try {
        await untilAbort(refreshing, signal);
      } catch (error) {
        signal.throwIfAborted();
        if (!(error instanceof ApiError && error.renewal === "rejected"))
          throw error;
        denial = error;
      }
    }
    return denial;
  }
  async function snapshot(context: AuthContext) {
    context.signal.throwIfAborted();
    let denial = await settled(context.signal);
    let version: number;
    let value: AuthCredentials;
    for (;;) {
      if (denial && context.transport !== "http" && context.transport !== "sse")
        throw denial;
      version = generation;
      value = provider?.getCredentials
        ? await untilAbort(
            Promise.resolve(provider.getCredentials(context)),
            context.signal,
          )
        : {};
      // A renewal that started or finished meanwhile replaces what was just read.
      if (!refreshing && version === generation) break;
      denial = await settled(context.signal);
    }
    const carriers: readonly string[] = CARRIERS[context.transport];
    for (const key of ["headers", "query", "subprotocols"] as const)
      if (value[key] !== undefined && !carriers.includes(key))
        throw new TypeError(
          `${context.transport} credentials cannot use ${key}; return ${carriers.join(" or ")}`,
        );
    return { value, version, denial };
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
                  { code: "credentials_renewal_timeout", renewal: "failed" },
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
    } catch (cause) {
      signal.throwIfAborted();
      throw renewalFailure(cause);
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
  function fetchFor(
    transport: "http" | "sse",
    request = config.fetch ?? globalThis.fetch,
  ): typeof globalThis.fetch {
    const fetch: typeof globalThis.fetch = async (input, init) => {
      try {
        return await request(input, init);
      } catch (cause) {
        init?.signal?.throwIfAborted();
        if (transport === "sse" || cause instanceof ApiError) throw cause;
        throw new TransportError("HTTP request failed", { cause });
      }
    };
    if (!provider) return fetch;
    return async (input, init) => {
      const url = new URL(input instanceof Request ? input.url : input);
      const signal = init?.signal ?? lifetime;
      const context = { transport, url, signal };
      const send = async () => {
        const { value, ...attempt } = await snapshot(context);
        const headers = new Headers(value.headers);
        new Headers(init?.headers).forEach((value, key) =>
          headers.set(key, value),
        );
        if (init?.body instanceof FormData) headers.delete("Content-Type");
        const response = await fetch(input, { ...init, headers });
        return { response, ...attempt };
      };
      const { response, version, denial } = await send();
      if (response.status !== 401 || !provider.onCredentialsExpired)
        return response;
      if (denial) {
        renewals.set(response, { renewal: "rejected", cause: denial.cause });
        return response;
      }
      try {
        const method = (init?.method ?? "GET").toUpperCase();
        const retry =
          !(input instanceof Request) &&
          !(init?.body instanceof ReadableStream) &&
          (method === "GET" ||
            method === "HEAD" ||
            provider.allowWriteRetry?.({ ...context, method }) === true);
        const renewed = await expired(context, version);
        if (!renewed || !retry) {
          renewals.set(response, { renewal: renewed ? "renewed" : "declined" });
          return response;
        }
      } catch (error) {
        if (
          !signal.aborted &&
          error instanceof ApiError &&
          error.renewal === "rejected"
        ) {
          renewals.set(response, { renewal: "rejected", cause: error.cause });
          return response;
        }
        await response.body?.cancel().catch(() => {});
        signal.throwIfAborted();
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
    checkCaller,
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
