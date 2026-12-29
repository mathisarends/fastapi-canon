export type CanonInternalServerErrorEmbedded = {
  code: "internal_error";
  detail?: string;
  instance?: string;
  title: string;
  type: "urn:fastapi-canon:problem/internal_error";
  [key: string]: unknown;
};
