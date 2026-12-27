export { createClient, type Client } from "./client.js";
export type { ClientOptions } from "./context.js";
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
export {
  HttpError,
  HttpTimeoutError,
  isHttpError,
} from "./transport/http-errors.js";
export {
  EventStreamError,
  EventStreamParseError,
} from "./transport/http-errors.js";
export const problemCodes = {
  internalError: "internal_error",
  validationError: "validation_error",
} as const;
export type {
  CanonInternalServerErrorEmbedded,
  InternalServerProblem,
  RequestValidationProblem,
  RunRequest,
} from "./models.js";
export type {
  RunCompleted,
  RunEvent,
  RunFailed,
  RunStarted,
  TokenDelta,
} from "./events.js";
export type { StreamPromptProblem, StreamRunEventsProblem } from "./errors.js";
export type {
  RequestOptions,
  StreamPromptErrorBody,
  StreamPromptParams,
  StreamRunEventsErrorBody,
  StreamRunEventsParams,
} from "./transport/sse/index.js";
export { RunEventType } from "./transport/sse/types.js";
