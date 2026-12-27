import type { createClient } from "./client.ts";
import { sessionAuth, type ClientAuth, type ClientConfig } from "./transport/auth.ts";
import { connectionVariables, WebSocketClient } from "./transport/websocket/client.ts";
import { WebSocketRenewals } from "./transport/websocket/core.ts";
import type { WebSocketConnectionState } from "./transport/websocket/index.ts";
import { resolveSocketEndpoint, type SocketInfo, type SocketVariables } from "./transport/websocket/sockets.ts";

export interface ClientOptions extends ClientConfig {
  auth?: ClientAuth;
  websocket?: WebSocketOptions | WebSocketAdapter;
}

type ConnectionOptions = NonNullable<Parameters<typeof WebSocketClient.connect>[0]>;

export type WebSocketOptions = Omit<ConnectionOptions, "lazy" | "openConnections" | "pathVariables" | "signal" | "credentials" | "onCredentialsExpired" | "renewals">;

type Injected = Parameters<typeof WebSocketClient.withTransports>;
export type WebSocketAdapter = NonNullable<Injected[1]> & {
  readonly transports: Injected[0];
};

/** Options for a session's dedicated WebSocket connection. */
export interface WebSocketConnectOptions {
  /** Reconnect dropped sockets; defaults to `false`. */
  reconnect?: boolean;
  /** Cancels opening; aborting it later closes the connection. */
  signal?: AbortSignal;
  onStateChange?: ConnectionOptions["onStateChange"];
}

/** A dedicated WebSocket connection and the context of its API classes. */
export interface Connection {
  client: WebSocketClient;
  context: Context;
}

export interface Context {
  signal(signal?: AbortSignal): AbortSignal;
  close(): Promise<void>;
  websocket(): Promise<WebSocketClient>;
  connect(connections: ConnectionOptions["openConnections"], options?: WebSocketConnectOptions, pathVariables?: ConnectionOptions["pathVariables"]): Promise<Connection>;
  socketUrl(socket: SocketInfo, values?: SocketVariables, query?: Readonly<Record<string, unknown>>): string;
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

  /** Open a dedicated WebSocket connection for a session class. */
  protected static connection(resource: Resource, connections: ConnectionOptions["openConnections"], options?: WebSocketConnectOptions, pathVariables?: ConnectionOptions["pathVariables"]): Promise<Connection> {
    return resource.#context.connect(connections, options, pathVariables);
  }

  protected static socketUrl(resource: Resource, socket: SocketInfo, values?: SocketVariables, query?: Readonly<Record<string, unknown>>): string {
    return resource.#context.socketUrl(socket, values, query);
  }
}

/** A dedicated WebSocket connection that runs one namespace's operations. */
export abstract class SessionResource extends Resource implements AsyncDisposable {
  readonly #client: WebSocketClient;

  constructor(connection: Connection) {
    super(connection.context);
    this.#client = connection.client;
  }

  get state(): WebSocketConnectionState {
    return this.#client.state;
  }

  /** Settles once the connection has closed for good. */
  get closed(): Promise<unknown> {
    return this.#client.closed;
  }

  close(): Promise<void> {
    return this.#client.close();
  }

  [Symbol.asyncDispose](): Promise<void> {
    return this.close();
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
    ...(options.websocket && {
      websocket: "transports" in options.websocket
        ? { ...options.websocket, closeTransport: false }
        : { ...options.websocket, reconnect: false, onStateChange: undefined },
    }),
  };
}

export function makeContext(options: ClientOptions, create: typeof createClient): Context {
  const adapter = options.websocket && "transports" in options.websocket
    ? options.websocket : undefined;
  const config = {
    ...options,
    baseUrl: resolveBaseUrl(options.baseUrl),
    websocket: options.websocket && !("transports" in options.websocket)
      ? options.websocket : undefined,
  };
  const life = new AbortController();
  const auth = sessionAuth(config.auth, life.signal, () => create(renewalOptions(options)));
  function callSignal(signal?: AbortSignal): AbortSignal {
    auth.checkCaller(signal);
    return signal ? AbortSignal.any([life.signal, signal]) : life.signal;
  }
  const socketBase = { baseUrl: config.baseUrl.replace(/^http/i, "ws").replace(/\/$/, "") };
  function socketUrl(socket: SocketInfo, values?: SocketVariables, query?: Readonly<Record<string, unknown>>): string {
    const connected = adapter
      ? { ...socketBase, ...adapter.variables }
      : connectionVariables({ ...socketBase, ...config.websocket });
    return String(resolveSocketEndpoint(socket, connected, values, query).url);
  }
  const renewals = new WebSocketRenewals();
  function openWebSocket(lifetime: AbortSignal, options: Pick<ConnectionOptions, "lazy" | "openConnections" | "pathVariables" | "reconnect" | "onStateChange">): Promise<WebSocketClient> {
    if (adapter) {
      if (
        options.reconnect ||
        options.onStateChange !== undefined ||
        ("reconnect" in adapter && adapter.reconnect) ||
        ("onStateChange" in adapter && adapter.onStateChange !== undefined)
      )
        throw new TypeError(
          "WebSocketAdapter cannot reconnect or observe connection state. Supply socketFactory instead.",
        );
      return Promise.resolve(WebSocketClient.withTransports(adapter.transports, {
        ...adapter,
        closeTransport: options.lazy && adapter.closeTransport,
        variables: { ...socketBase, ...adapter.variables },
      }));
    }
    const versions = new Map<string, number>();
    return WebSocketClient.connect({
      ...socketBase,
      ...config.websocket, ...options, signal: lifetime, renewals,
      ...(config.auth && {
        credentials: async (endpoint, openingSignal) => {
          const signal = openingSignal ? AbortSignal.any([openingSignal, lifetime]) : lifetime;
          const url = new URL(endpoint.url);
          const { value, version } = await auth.credentials({transport:"websocket", url: new URL(url), signal});
          versions.set(url.href, version);
          for (const [key, entry] of Object.entries(value.query ?? {})) url.searchParams.set(key, entry);
          return {url, subprotocols: [...new Set([...(endpoint.subprotocols ?? []), ...(value.subprotocols ?? [])])]};
        },
        // Other connections wait for the same renewal, so only the client's own end cancels it.
        ...(config.auth.onCredentialsExpired && {onCredentialsExpired: ({endpoint, confirmed}) =>
          auth.renew(
            {transport:"websocket", url:new URL(endpoint.url), signal: life.signal},
            versions.get(new URL(endpoint.url).href),
            confirmed,
          )}),
      }),
      socketConnectionFactory: (url, protocols) => {
        lifetime.throwIfAborted();
        const socket: ReturnType<NonNullable<WebSocketOptions["socketConnectionFactory"]>> = config.websocket?.socketConnectionFactory?.(url, protocols)
          ?? browserSocket(url, protocols);
        const close = () => socket.close();
        lifetime.addEventListener("abort", close, {once:true});
        socket.addEventListener("close", () => lifetime.removeEventListener("abort", close));
        return socket;
      },
      streamSocketFactory: (url, protocols) => {
        lifetime.throwIfAborted();
        const socket: ReturnType<NonNullable<WebSocketOptions["streamSocketFactory"]>> = config.websocket?.streamSocketFactory?.(url, protocols)
          ?? browserSocket(url, protocols);
        const close = () => socket.close();
        lifetime.addEventListener("abort", close, {once:true});
        socket.addEventListener("close", () => lifetime.removeEventListener("abort", close));
        return socket;
      },
    });
  }
  let opening = adapter
    ? openWebSocket(life.signal, { lazy: true })
    : undefined;
  async function websocket(): Promise<WebSocketClient> {
    auth.checkCaller();
    life.signal.throwIfAborted();
    if (!opening) {
      const pending: Promise<WebSocketClient> = openWebSocket(life.signal, {lazy: true}).catch(error => {
        if (opening === pending) opening = undefined;
        throw error;
      });
      opening = pending;
      // The next call replaces a shared connection that closed for good.
      void pending.then(async client => {
        await client.closed;
        if (opening === pending) opening = undefined;
        // Closing aborts calls, so let them settle with the failure that ended the connection.
        await new Promise(resolve => setTimeout(resolve));
        await client.close();
      }).catch(() => {});
    }
    const client = await opening;
    life.signal.throwIfAborted();
    return client;
  }
  const connections = new Set<WebSocketClient>();
  async function connect(names: ConnectionOptions["openConnections"], options: WebSocketConnectOptions = {}, pathVariables?: ConnectionOptions["pathVariables"]): Promise<Connection> {
    auth.checkCaller(options.signal);
    life.signal.throwIfAborted();
    const ended = new AbortController();
    const lifetime = AbortSignal.any([life.signal, ended.signal, ...(options.signal ? [options.signal] : [])]);
    const client = await openWebSocket(lifetime, {
      lazy: false, openConnections: names, pathVariables, reconnect: options.reconnect ?? false, onStateChange: options.onStateChange,
    });
    if (lifetime.aborted) {
      await client.close();
      lifetime.throwIfAborted();
    }
    connections.add(client);
    lifetime.addEventListener("abort", () => void client.close(), {once:true});
    void client.closed.then(() => {
      connections.delete(client);
      ended.abort();
    });
    return {client, context: {
      ...context,
      signal: signal => signal ? AbortSignal.any([lifetime, signal]) : lifetime,
      websocket: async () => {
        lifetime.throwIfAborted();
        return client;
      },
      close: () => client.close(),
    }};
  }
  let closing: Promise<void> | undefined;
  function close(): Promise<void> {
    if (!closing) {
      const clients = [...connections].map(client => client.close());
      closing = Promise.all([opening?.then(client => client.close(), () => {}), ...clients]).then(() => {});
      life.abort();
    }
    return closing;
  }
  const context: Context = {
    close,
    signal: callSignal,
    websocket, connect, socketUrl,
  };
  return context;
}

// The transports send any ArrayBufferView. TypeScript 6 types WebSocket.send
// with ArrayBuffer-backed views only, so the transports declare their own shape.
function browserSocket<T>(url: string | URL, protocols?: readonly string[]): T {
  const Socket = WebSocket as unknown as new (url: string | URL, protocols?: string[]) => T;
  return new Socket(url, protocols && [...protocols]);
}
