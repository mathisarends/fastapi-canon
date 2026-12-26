export { createClient, type Client } from "./client.js";
export type { ClientOptions } from "./context.js";
export type {
  ClientAuth,
  AuthContext,
  AuthCredentials,
} from "./runtime/auth.js";
export type * from "./models.js";
export { problemFrom } from "./problems.js";
export type {
  ProblemByCode,
  StreamPromptProblem,
  StreamRunEventsProblem,
} from "./problems.js";
export {
  ApiError,
  ProblemError,
  ProtocolError,
  TransportError,
  type Problem,
  type ValidationIssue,
} from "./runtime/problem.js";
export {
  HttpError,
  HttpTimeoutError,
  isHttpError,
} from "./runtime/http-errors.js";
export {
  EventStreamError,
  EventStreamParseError,
} from "./runtime/http-errors.js";
export { RunEventType } from "./runtime/sse/types.js";
export type {
  RequestOptions,
  StreamPromptErrorBody,
  StreamPromptParams,
  StreamRunEventsErrorBody,
  StreamRunEventsParams,
} from "./runtime/sse/index.js";
export const problemCodes = {
  internalError: "internal_error",
  validationError: "validation_error",
} as const;
