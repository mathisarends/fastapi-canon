import {
  createClient,
  type ClientOptions,
  type WebSocketOptions,
  type WebSocketConnectionState,
  type WebSocketClientCall,
  type WebSocketClientMiddleware,
  type WebSocketRequestOptions,
  type ConnectionName,
} from "@example/api";

const middleware: WebSocketClientMiddleware = {
  async request(call: WebSocketClientCall, next: () => Promise<unknown>) {
    const connection: string | undefined = call.connection;
    void connection;
    return next();
  },
};
const websocket: WebSocketOptions = {
  reconnect: true,
  middleware: [middleware],
  onStateChange(connection: ConnectionName, state: WebSocketConnectionState) {
    void connection;
    void state;
  },
  // @ts-expect-error Credentials are supplied by client auth.
  credentials: () => ({}),
};
const options: ClientOptions = {
  baseUrl: "https://example.test",
  auth: { onCredentialsExpired: async () => false },
  websocket,
  // @ts-expect-error This target never performs an HTTP fetch.
  credentials: "include",
};
const api = createClient(options);
const request: WebSocketRequestOptions = { signal: AbortSignal.timeout(1000) };
await api.projects.cancel({ projectId: 1 }, request);
await api.close();
