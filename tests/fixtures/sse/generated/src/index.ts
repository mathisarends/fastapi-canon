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
  InternalServerProblem,
  RequestValidationProblem,
} from "./models.ts";
export type {
  DoneEvent,
  FixtureEvent,
  Metadata,
  NestedEvent,
} from "./events.ts";
export type { NestedEventsProblem } from "./errors.ts";
export type {
  Event,
  NestedEventsErrorBody,
  NestedEventsParams,
  RequestOptions,
} from "./transport/sse/index.ts";
export {
  FixtureEventType,
  MetadataMode,
  RunUpdateType,
} from "./transport/sse/types.ts";
export * as runs from "./runs/index.ts";
