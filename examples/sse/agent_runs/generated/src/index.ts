export { createClient, type Client } from "./client.ts";
export type { ClientOptions } from "./context.ts";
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
export {
  HttpError,
  HttpTimeoutError,
  isHttpError,
} from "./transport/http-errors.ts";
export {
  EventStreamError,
  EventStreamParseError,
} from "./transport/http-errors.ts";
export const problemCodes = {
  internalError: "internal_error",
  validationError: "validation_error",
} as const;
export type {
  CanonInternalServerErrorEmbedded,
  InternalServerProblem,
  RequestValidationProblem,
  RunRequest,
} from "./models.ts";
export type {
  RunCompleted,
  RunEvent,
  RunFailed,
  RunStarted,
  TokenDelta,
} from "./events.ts";
export type {
  RequestOptions,
  StreamPromptErrorBody,
  StreamPromptParams,
  StreamRunEventsErrorBody,
  StreamRunEventsParams,
} from "./transport/sse/index.ts";
export { RunEventType } from "./transport/sse/types.ts";
