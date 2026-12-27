import assert from "node:assert/strict";
import { test } from "node:test";
import { ApiError, createClient, HttpError, isHttpError, ProblemError, problemFrom, ProtocolError, TransportError } from "../../../examples/sse/agent_runs/generated/src/index.js";
import { closeErrorCode } from "../../../examples/sse/agent_runs/generated/src/transport/problem.js";
import { consumeWithErrors, decodeValidationError } from "../../../examples/sse/agent_runs/errors.js";

type MissingProblem = {
  code: "missing";
  status: 404;
  title: "Not found";
  type: "urn:example:missing";
};

if (false) {
  // @ts-expect-error A generic argument does not replace body validation.
  isHttpError<MissingProblem>(new Error());
}

function isMissingProblem(value: unknown): value is MissingProblem {
  return typeof value === "object" && value !== null
    && "code" in value && value.code === "missing"
    && "status" in value && value.status === 404
    && "title" in value && value.title === "Not found"
    && "type" in value && value.type === "urn:example:missing";
}

test("HTTP error guards validate bodies before narrowing details", () => {
  const body: MissingProblem = {
    code: "missing", status: 404, title: "Not found", type: "urn:example:missing",
  };
  const error: unknown = new HttpError(404, body, new Response(null, { status: 404 }));
  if (!isHttpError(error, isMissingProblem)) assert.fail("Expected a validated problem");
  const code: "missing" = error.details.code;
  assert.equal(code, "missing");
  for (const details of ["<html>Bad gateway</html>", undefined, null, {}, { code: "missing" }, { ...body, status: 500 }]) {
    const unexpected = new HttpError(404, details, new Response(null, { status: 404 }));
    assert.equal(isHttpError(unexpected, isMissingProblem), false);
    assert.ok(unexpected instanceof HttpError);
    assert.equal(unexpected.details, details);
  }
  for (const other of [body, new Error("network"), new TransportError("network"), null]) {
    assert.equal(isHttpError(other, isMissingProblem), false);
  }
});

test("HTTP error guards do not invoke body validators for non-HTTP failures", () => {
  let calls = 0;
  const validator = (_value: unknown): _value is MissingProblem => { calls++; return false; };
  assert.equal(isHttpError(new TransportError("offline"), validator), false);
  assert.equal(calls, 0);
});

test("body guards leave status and operation checks to callers", () => {
  const body = { code: "missing", status: 404, title: "Not found", type: "urn:example:missing" };
  const error = new HttpError(502, body, new Response(null, { status: 502 }));
  assert.equal(isHttpError(error, isMissingProblem), true);
  assert.equal(error.status, 502);
});

test("problemFrom reads problems and rejects other failures", () => {
  const problem = { type: "urn:example:missing", title: "Not found", code: "missing", detail: "Gone", retry_after: 3 };
  const response = (status: number) => new Response(null, { status });
  assert.equal(problemFrom(new ProblemError(problem)), problem);
  assert.deepEqual(problemFrom(new HttpError(404, problem, response(404))), { ...problem, status: 404 });
  assert.deepEqual(problemFrom(new HttpError(404, { ...problem, status: 404 }, response(404))), { ...problem, status: 404 });
  for (const failure of [
    null, "boom", problem, new Error("boom"), new TransportError("offline"),
    { problem: { title: "No type" } },
    new HttpError(502, "<html>Bad gateway</html>", response(502)),
    new HttpError(502, { ...problem, status: 404 }, response(502)),
  ]) {
    assert.equal(problemFrom(failure), null);
  }
});

const validation = {
  type: "urn:fastapi-canon:problem/validation_error",
  title: "Request validation failed",
  code: "validation_error",
  status: 422,
  issues: [{ code: "too_small", message: "Value too small", path: ["query", "delay"] }],
};

test("only machine-readable close reasons become error codes", () => {
  assert.equal(closeErrorCode("project_missing", "connection_lost"), "project_missing");
  for (const reason of ["", "1008", "Access denied", "xy", "error.message"]) {
    assert.equal(closeErrorCode(reason, "connection_lost"), "connection_lost");
  }
});

test("ApiError exposes validated issues and keeps unknown problem extensions", () => {
  const error = new ProblemError(validation);
  assert.ok(error instanceof ApiError);
  assert.equal(error.code, "validation_error");
  assert.equal(error.status, 422);
  assert.equal(error.message, validation.title);
  assert.deepEqual(error.issues, validation.issues);
  const issue = { code: "invalid_integer", message: "Expected an integer", path: ["body", 0] };
  assert.deepEqual(new ProblemError({ ...validation, issues: [issue] }).issues, [issue]);
  for (const issues of [null, 1, [null], [1], [{}], [{ code: "x" }], [{ ...issue, path: null }], [{ ...issue, path: [false] }]]) {
    const malformed = new ProblemError({ ...validation, issues });
    assert.deepEqual(malformed.issues, []);
    assert.deepEqual(malformed.problem.issues, issues);
  }
  assert.deepEqual(new ProblemError({ ...validation, code: "other_problem" }).issues, []);
  assert.equal(new HttpError(503, null, new Response(null, { status: 503 })).code, "http_503");
  assert.equal(new TransportError("offline").code, "transport_error");
  assert.equal(new ApiError("failed").code, "api_error");
});

test("consumer example handles validation problems and rethrows other failures", async t => {
  t.mock.method(console, "error", () => {});
  const makeClient = (body: unknown, contentType: string) => createClient({
    baseUrl: "http://example.test",
    fetch: async () => new Response(JSON.stringify(body), { status: 422, headers: { "Content-Type": contentType } }),
  });
  await consumeWithErrors(makeClient(validation, "application/problem+json"), "demo");
  for (const invalid of [
    { ...validation, code: "other_problem" },
    { ...validation, issues: undefined },
    { ...validation, issues: [{}] },
    { ...validation, status: 400 },
  ]) {
    await assert.rejects(() => consumeWithErrors(makeClient(invalid, "application/problem+json"), "demo"),
      error => error instanceof ProtocolError && error.status === 422);
  }
  const other = { ...validation, type: "urn:unknown", code: "other_problem", issues: undefined };
  await assert.rejects(() => consumeWithErrors(makeClient(other, "application/problem+json"), "demo"), ProblemError);
  for (const unexpected of [[], "<html>Bad gateway</html>", null, validation]) {
    await assert.rejects(() => consumeWithErrors(makeClient(unexpected, "application/json"), "demo"), HttpError);
  }
});

test("consumer decoder accepts only well-formed validation problems", () => {
  assert.equal(decodeValidationError(new ProblemError(validation)), validation);
  for (const problem of [
    { ...validation, code: "other_problem" },
    { ...validation, status: 400 },
    { ...validation, issues: [{}] },
    { ...validation, issues: "invalid" },
  ]) {
    assert.equal(decodeValidationError(new ProblemError(problem)), undefined);
  }
  const response = new Response(null, { status: 422 });
  assert.equal(decodeValidationError(new HttpError(422, validation, response)), undefined);
  assert.equal(decodeValidationError(new TransportError("offline")), undefined);
});
