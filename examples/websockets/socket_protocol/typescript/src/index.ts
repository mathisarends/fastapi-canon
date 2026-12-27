export { createClient, type CalculatorClient } from "./client.js";
export type {
  ClientOptions,
  WebSocketOptions,
  WebSocketAdapter,
  WebSocketConnectOptions,
} from "./context.js";
export type {
  ClientAuth,
  AuthContext,
  AuthCredentials,
} from "./transport/auth.js";
export { problemFrom } from "./problems.js";
export type { ProblemByCode } from "./problems.js";
export {
  ApiError,
  ProblemError,
  ProtocolError,
  TransportError,
  type Problem,
  type ValidationIssue,
} from "./transport/problem.js";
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
} from "./transport/websocket/index.js";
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
} from "./transport/websocket/index.js";
export const problemCodes = {} as const;
export * as calculator from "./calculator/index.js";
