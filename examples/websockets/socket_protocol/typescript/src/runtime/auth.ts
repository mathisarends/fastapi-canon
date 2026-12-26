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
   * start another. Calls on any other client wait for the renewal to finish.
   * `confirmed` is false when a WebSocket handshake failed without a visible
   * status. The credentials may have expired, or the server may be down.
   */
  onCredentialsExpired?(
    context: AuthContext & {
      readonly client: ReturnType<typeof createClient>;
      readonly confirmed: boolean;
    },
  ): void | boolean | Promise<void | boolean>;
}

const CARRIERS = {
  http: ["headers"],
  sse: ["headers"],
  websocket: ["query", "subprotocols"],
} as const;

const RENEWAL_WAIT_MS = 30_000;

export function sessionAuth(
  provider: ClientAuth | undefined,
  lifetime: AbortSignal,
  renewalClient: () => ReturnType<typeof createClient>,
) {
  let generation = 0;
  let refreshing: Promise<boolean> | undefined;
  let renewalSignal: AbortSignal | undefined;
  /** Returns the error of a failed renewal, whose credentials stay in use. */
  async function settled(signal: AbortSignal) {
    let failure: { readonly error: unknown } | undefined;
    if (!refreshing) return failure;
    const limit = new AbortController();
    const timer = setTimeout(
      () =>
        limit.abort(
          new TransportError(
            `The credential renewal did not finish within ${RENEWAL_WAIT_MS} ms. ` +
              "Inside onCredentialsExpired, call the client it receives.",
            { code: "credentials_renewal_timeout" },
          ),
        ),
      RENEWAL_WAIT_MS,
    );
    const waiting = AbortSignal.any([signal, limit.signal]);
    try {
      while (refreshing) {
        failure = undefined;
        try {
          await untilAbort(refreshing, waiting);
        } catch (error) {
          waiting.throwIfAborted();
          failure = { error };
        }
      }
    } finally {
      clearTimeout(timer);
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
      // A renewal that started meanwhile replaces what was just read.
      if (!refreshing) break;
      failure = await settled(context.signal);
    }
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
    const signal = AbortSignal.any([lifetime]);
    renewalSignal = signal;
    try {
      return await provider?.onCredentialsExpired?.({
        ...context,
        client,
        signal,
        confirmed,
      });
    } finally {
      lifetime.removeEventListener("abort", end);
      end();
    }
  }
  /** Rejects calls that would wait for the renewal they are part of. */
  function checkCaller(signal: AbortSignal | undefined) {
    if (signal && signal === renewalSignal)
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
