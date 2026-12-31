import type { createClient } from "./client.ts";
import { sessionAuth, type ClientAuth, type ClientConfig } from "./transport/auth.ts";
import { createClient as createStreams } from "./transport/sse/client.ts";

export interface ClientOptions extends ClientConfig {
  auth?: ClientAuth;
}

export interface Context {
  signal(signal?: AbortSignal): AbortSignal;
  close(): Promise<void>;
  sse: ReturnType<typeof createStreams>;
}

/** Gives the generated API classes their client's shared transports. */
export abstract class Resource {
  readonly #context: Context;

  constructor(parent: Context | Resource) {
    this.#context = parent instanceof Resource ? parent.#context : parent;
  }

  protected static context(resource: Resource): Context {
    return resource.#context;
  }

}

function resolveBaseUrl(value: string): string {
  if (/^[a-z][a-z0-9+.-]*:/i.test(value)) return value;
  if (!value.trim() || !globalThis.location || /^[\/\\]{2}/.test(value.trim())) {
    throw new TypeError("Relative baseUrl requires a browser and a same-origin path");
  }
  const url = new URL(value, globalThis.location.href);
  if (url.origin !== globalThis.location.origin) {
    throw new TypeError("Relative baseUrl must stay on the page origin");
  }
  return url.href;
}

/** The options of the client that a credential renewal calls. */
function renewalOptions({ auth, ...options }: ClientOptions): ClientOptions {
  return {
    ...options,
    ...(auth?.getCredentials && {
      auth: { getCredentials: context => auth.getCredentials?.(context) ?? {} },
    }),
  };
}

export function makeContext(options: ClientOptions, create: typeof createClient): Context {
  const config = {
    ...options,
    baseUrl: resolveBaseUrl(options.baseUrl),
  };
  const life = new AbortController();
  const auth = sessionAuth(config, config.auth, life.signal, () => create(renewalOptions(options)));
  function callSignal(signal?: AbortSignal): AbortSignal {
    auth.checkCaller(signal);
    return signal ? AbortSignal.any([life.signal, signal]) : life.signal;
  }
  let closing: Promise<void> | undefined;
  function close(): Promise<void> {
    if (!closing) {
      closing = Promise.resolve();
      life.abort();
    }
    return closing;
  }
  const context: Context = {
    close,
    signal: callSignal,
    sse: createStreams({...config, fetch: auth.fetchFor("sse")}),
  };
  return context;
}
