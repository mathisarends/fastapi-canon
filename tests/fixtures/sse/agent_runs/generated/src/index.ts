export { createClient, type Client } from "./client.ts";
export type { ClientOptions } from "./context.ts";
export type {
  ClientAuth,
  AuthContext,
  AuthCredentials,
} from "./transport/auth.ts";
export { problemFrom } from "./problems.ts";
export type {
  InputIssue,
  ProblemByCode,
  ValidationProblem,
} from "./problems.ts";
export {
  ApiError,
  ProblemError,
  ProtocolError,
  TransportError,
  IssueCode,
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
export const ProblemCode = {
  INTERNAL_ERROR: "internal_error",
  VALIDATION_ERROR: "validation_error",
} as const;
export type ProblemCode = (typeof ProblemCode)[keyof typeof ProblemCode];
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
  StreamPromptField,
  StreamPromptProblem,
  StreamRunEventsProblem,
} from "./errors.ts";
export type {
  RequestOptions,
  StreamPromptErrorBody,
  StreamPromptParams,
  StreamRunEventsErrorBody,
  StreamRunEventsParams,
} from "./transport/sse/index.ts";
export { RunEventType } from "./transport/sse/types.ts";
