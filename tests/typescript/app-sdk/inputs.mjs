import assert from "node:assert/strict";
import {
  ApiError,
  createClient,
  IssueCode,
  ProblemCode,
  ProblemError,
  problemFrom,
  TransportError,
} from "@example/api";

const baseUrl = process.argv[2];
await using api = createClient({ baseUrl });
const { changes, create, events, remove, rename } = api.projects;
const body = { projectName: "Atlas" };
const open = async (input) => Array.fromAsync(events({ body: input }));

async function rejected(call, operation) {
  const error = await call().then(
    () => assert.fail("The server accepted the input"),
    (reason) => reason,
  );
  const problem = operation.problemFrom(error);
  assert.equal(problem?.code, ProblemCode.VALIDATION_ERROR);
  return { error, problem, issues: problem.issues };
}
const located = ({ source, field, path }) => [source, field, path];

for (const [call, operation] of [
  [(input) => create({ body: input }), create],
  [open, events],
]) {
  const { error, problem, issues } = await rejected(
    () =>
      call({
        projectName: "Atlas",
        members: [{ firstName: "Jane" }, { firstName: "J" }],
        memberRoles: { "lead.first_name": { firstName: "J" } },
        account: { kind: "bank", accountId: "x" },
        comments: [{ commentText: "Hi", childComments: [{ commentText: "x" }] }],
      }),
    operation,
  );
  assert.equal(problem.status, 422);
  assert.deepEqual(issues.map(located).sort(), [
    ["body", "account.accountId", ["account", "accountId"]],
    [
      "body",
      "comments.0.childComments.0.commentText",
      ["comments", 0, "childComments", 0, "commentText"],
    ],
    [
      "body",
      "memberRoles.lead.first_name.firstName",
      ["memberRoles", "lead.first_name", "firstName"],
    ],
    ["body", "members.1.firstName", ["members", 1, "firstName"]],
  ]);
  const short = issues.find(({ field }) => field === "members.1.firstName");
  assert.equal(short.code, IssueCode.TOO_SHORT);
  assert.equal(short.message, "Value too short");
  assert.equal(short.limit, 2);
  assert.equal("exclusive" in short, false);
  const wire = ["body", "members", 1, "first_name"];
  const sent = (issue) => assert.deepEqual(issue.path, wire);
  sent(error.issues.find(({ path }) => path[1] === "members"));
  sent(
    problemFrom(error, ProblemCode.VALIDATION_ERROR).issues.find(
      ({ path }) => path[1] === "members",
    ),
  );
}

const unknown = await rejected(
  () => create({ body: { ...body, extra_key: 1, projectName: undefined } }),
  create,
);
assert.deepEqual(unknown.issues.map(located).sort(), [
  ["body", null, ["extra_key"]],
  ["body", "projectName", ["projectName"]],
]);

const model = await rejected(
  () => create({ body: { projectName: "orphan" } }),
  create,
);
assert.deepEqual(model.issues.map(located), [["body", null, []]]);
assert.equal(model.issues[0].message, "Add an owner");
assert.equal("limit" in model.issues[0], false);

const ambiguous = await rejected(
  () => create({ body: { ...body, location: { street_name: "x" } } }),
  create,
);
for (const issue of ambiguous.issues)
  assert.deepEqual(located(issue), ["body", null, ["location", "street_name"]]);

const sources = await rejected(
  () => create({ body: { projectName: 1 }, projectName: 0, xPageSize: "x" }),
  create,
);
assert.deepEqual(sources.issues.map(located).sort(), [
  ["body", "projectName", ["projectName"]],
  ["header", "xPageSize", ["xPageSize"]],
  ["query", "projectName", ["projectName"]],
]);

await using tracked = createClient({ baseUrl, headers: { cookie: "visit_count=x" } });
const cookie = await rejected(() => tracked.projects.create({ body }), create);
assert.deepEqual(cookie.issues.map(located), [
  ["cookie", null, ["visit_count"]],
]);

const identifier = await rejected(() => remove({ projectId: "x" }), remove);
assert.deepEqual(identifier.issues.map(located), [
  ["path", "projectId", ["projectId"]],
]);

const params = await rejected(
  () => rename({ project: { members: [{ firstName: "J" }] }, revisionNumber: "x" }),
  rename,
);
assert.deepEqual(params.issues.map(located).sort(), [
  ["params", "project.members.0.firstName", ["project", "members", 0, "firstName"]],
  ["params", "project.projectName", ["project", "projectName"]],
  ["params", "revisionNumber", ["revisionNumber"]],
]);
const revision = await rejected(
  () => rename({ project: body, revisionNumber: 0 }),
  rename,
);
assert.equal(revision.issues[0].limit, 0);
assert.equal(revision.issues[0].exclusive, true);
const unowned = await rejected(
  () => rename({ project: { projectName: "orphan" }, revisionNumber: 1 }),
  rename,
);
assert.equal(unowned.issues[0].message, "Add an owner");
const stream = await rejected(async () => {
  await using opened = await changes({ projectId: "x" });
  await opened.next();
}, changes);
assert.deepEqual(stream.issues.map(located), [
  ["params", "projectId", ["projectId"]],
]);

await assert.rejects(create({ body: { projectName: "taken" } }), (error) => {
  assert.equal(create.problemFrom(error)?.code, ProblemCode.PROJECT_NAME_TAKEN);
  assert.equal(remove.problemFrom(error), null);
  return true;
});

const validation = {
  type: "urn:fastapi-canon:problem/validation_error",
  title: "Request validation failed",
  status: 422,
  code: "validation_error",
};
const foreign = { path: ["payload", "name"], code: "required", message: "Field required" };
assert.deepEqual(
  create.problemFrom(new ProblemError({ ...validation, issues: [foreign] })).issues.map(located),
  [[null, null, ["payload", "name"]]],
);
for (const error of [
  new ProblemError(validation),
  new ProblemError({ ...validation, issues: [] }),
  new ProblemError({ ...validation, issues: [{ path: "name" }] }),
  new ProblemError({ ...validation, code: "internal_error", status: 500 }),
  new ApiError("Failed"),
  new TransportError("Offline"),
  new Error("Unrelated"),
  null,
])
  assert.equal(create.problemFrom(error), null);
