export { createClient, type AutomationClient } from "./client.ts";
export type {
  ClientOptions,
  WebSocketOptions,
  WebSocketAdapter,
  WebSocketConnectOptions,
} from "./context.ts";
export type {
  ClientAuth,
  AuthContext,
  AuthCredentials,
} from "./transport/auth.ts";
export { problemFrom } from "./problems.ts";
export type { ProblemByCode } from "./problems.ts";
export {
  ApiError,
  ProblemError,
  ProtocolError,
  TransportError,
  type Problem,
  type ValidationIssue,
} from "./transport/problem.ts";
export type {
  ClientTransport,
  WebSocketClientCall,
  WebSocketClientCallOutcome,
  WebSocketClientMiddleware,
  WebSocketConnectionState,
  WebSocketStreamInfo,
  WebSocketStreamOverflowHandler,
  ConnectionName,
  Endpoint,
  WebSocketRequestOptions,
} from "./transport/websocket/index.ts";
export {
  WebSocketError,
  WebSocketConnectError,
  WebSocketConnectionLostError,
  WebSocketRemoteError,
  WebSocketRequestTimeoutError,
  WebSocketResponseValidationError,
  WebSocketTransportError,
  WebSocketClosedError,
  WebSocketFailedError,
  WebSocketRefusedError,
  WebSocketOpenerError,
  BinaryStreamTimeoutError,
} from "./transport/websocket/index.ts";
export const problemCodes = {} as const;
export * as browser from "./browser/index.ts";
export * as tasks from "./tasks/index.ts";
