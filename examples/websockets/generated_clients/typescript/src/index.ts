export { createClient, type AutomationClient } from "./client.js";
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
} from "./runtime/auth.js";
export type * from "./models.js";
export { problemFrom } from "./problems.js";
export type {
  ProblemByCode,
  BrowserScreencastStartProblem,
  BrowserTabsOpenProblem,
  TasksCreateProblem,
  TasksDeleteProblem,
  TasksListProblem,
  TasksUpdatedProblem,
} from "./problems.js";
export {
  ApiError,
  ProblemError,
  ProtocolError,
  TransportError,
  type Problem,
  type ValidationIssue,
} from "./runtime/problem.js";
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
} from "./runtime/websocket/index.js";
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
} from "./runtime/websocket/index.js";
export const problemCodes = {} as const;
