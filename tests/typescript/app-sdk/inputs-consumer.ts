import {
  IssueCode,
  ProblemCode,
  problemFrom,
  type Client,
  type InputIssue,
} from "@example/api";
import type {
  CreateField,
  CreateProblem,
  RenameField,
} from "@example/api/projects";

declare function showFieldError(field: CreateField, message: string): void;
declare function showFormError(message: string): void;

export function handle(api: Client, error: unknown) {
  // @ts-expect-error Counting projects takes no input and declares no problems.
  void api.projects.count.problemFrom;
  // @ts-expect-error The ping takes no params.
  void api.projects.ping.problemFrom;
  const problem: CreateProblem | null = api.projects.create.problemFrom(error);
  switch (problem?.code) {
    case ProblemCode.PROJECT_NAME_TAKEN:
      return showFieldError("projectName", problem.title);
    case ProblemCode.VALIDATION_ERROR:
      for (const issue of problem.issues) {
        // @ts-expect-error Query names and form-level issues are no body fields.
        showFieldError(issue.field, issue.message);
        if (issue.source === "body" && issue.field !== null)
          showFieldError(issue.field, hints[issue.code]);
        else if (issue.source === "query")
          issue.field satisfies "projectName" | null;
        else if (issue.source === "cookie") issue.field satisfies null;
        else showFormError(issue.message);
        describe(issue);
      }
      return;
    case undefined:
      throw error;
    default:
      return problem satisfies never;
  }
}

export function describe(issue: InputIssue): string {
  issue.limit satisfies number | undefined;
  const bound = issue.exclusive ? "more than" : "at least";
  return `${issue.source}: ${issue.field ?? issue.path.join("/")} ${bound}`;
}

export function wirePath(error: unknown) {
  return problemFrom(error, ProblemCode.VALIDATION_ERROR)?.issues[0]?.path;
}

export const fields: CreateField[] = [
  "members",
  "members.0.firstName",
  "memberRoles.lead.firstName",
  "comments.0.childComments.1.childComments.2.commentText",
  // @ts-expect-error Wire names are not field names.
  "members.0.first_name",
  // @ts-expect-error A list needs an index.
  "members.first.firstName",
];
export const params: RenameField[] = ["revisionNumber", "project.projectName"];

const hints: Record<IssueCode, string> = {
  invalid_array: "Expected a list",
  invalid_boolean: "Expected yes or no",
  invalid_choice: "Choose one of the options",
  invalid_email: "Check the address",
  invalid_format: "Check the format",
  invalid_integer: "Expected a whole number",
  invalid_json: "Expected JSON",
  invalid_number: "Expected a number",
  invalid_object: "Expected an object",
  invalid_string: "Expected text",
  invalid_value: "Check this value",
  required: "Required",
  too_large: "Too large",
  too_long: "Too long",
  too_short: "Too short",
  too_small: "Too small",
  unexpected_field: "Unknown field",
};
