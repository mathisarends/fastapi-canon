export type CanonInternalServerErrorEmbedded = {
  code: "internal_error";
  detail?: string;
  instance?: string;
  title: string;
  type: "urn:fastapi-canon:problem/internal_error";
  [key: string]: unknown;
};

export type InternalServerProblem = {
  code: "internal_error";
  detail?: string;
  instance?: string;
  status: 500;
  title: string;
  type: "urn:fastapi-canon:problem/internal_error";
  [key: string]: unknown;
};

export type RequestValidationProblem = {
  code: "validation_error";
  detail?: string;
  instance?: string;
  issues: ({
    code: string;
    exclusive?: boolean;
    limit?: number;
    message: string;
    path: (string | number)[];
  })[];
  status: 422;
  title: string;
  type: "urn:fastapi-canon:problem/validation_error";
  [key: string]: unknown;
};

export type RunRequest = {
  prompt: string;
};
