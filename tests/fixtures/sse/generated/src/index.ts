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
export const problemCodes = {} as const;
export type { HttpValidationError, ValidationError } from "./models.js";
export type {
  DoneEvent,
  FixtureEvent,
  Metadata,
  NestedEvent,
} from "./events.js";
export type { NestedEventsProblem } from "./errors.js";
export type {
  NestedEventsErrorBody,
  NestedEventsParams,
  RequestOptions,
} from "./transport/sse/index.js";
export { FixtureEventType, MetadataMode } from "./transport/sse/types.js";
