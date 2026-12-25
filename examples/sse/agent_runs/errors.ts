import {
  HttpError, ProblemError, EventStreamParseError, TransportError,
  type Client, type RequestOptions, type RequestValidationProblem,
} from "./generated/index.js";

export async function consumeWithErrors(
  client: Client,
  runId: string,
  options: RequestOptions = {},
): Promise<void> {
  try {
    for await (const event of client.agentRuns.streamRunEvents({ runId }, options)) {
      if (event.type === "run.failed") console.error(event.message);
      else console.log(event);
    }
  } catch (error: unknown) {
    if (options.signal?.aborted) throw error;
    const problem = decodeValidationError(error);
    if (problem !== undefined) {
      console.error("Invalid stream parameters", problem.issues.map(item => item.message));
      return;
    }
    if (error instanceof ProblemError) {
      // Canon reports rejected requests and stream failures as problem details.
      console.error("Request failed", error.problem.code, error.problem.title);
    } else if (error instanceof HttpError) {
      // Responses that are not problem details, for example from a proxy.
      console.error("Unexpected HTTP response", error.status, error.details);
    } else if (error instanceof EventStreamParseError) {
      console.error("Invalid event JSON", error.data);
    } else if (error instanceof TransportError) {
      console.error("Stream transport failed", error.message);
    }
    throw error;
  }
}

// Consumer-local decoder: check the problem code and shape before using its fields.
export function decodeValidationError(error: unknown): RequestValidationProblem | undefined {
  if (!(error instanceof ProblemError)) return undefined;
  const problem: unknown = error.problem;
  return isValidationProblem(problem) ? problem : undefined;
}

function isValidationProblem(value: unknown): value is RequestValidationProblem {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  if (!("code" in value) || value.code !== "validation_error") return false;
  if (!("status" in value) || value.status !== 422) return false;
  return "issues" in value && Array.isArray(value.issues) && value.issues.every((item: unknown) => {
    if (typeof item !== "object" || item === null || Array.isArray(item)) return false;
    return "code" in item && typeof item.code === "string"
      && "message" in item && typeof item.message === "string"
      && "path" in item && Array.isArray(item.path)
      && item.path.every((part: unknown) => typeof part === "string" || Number.isInteger(part));
  });
}
