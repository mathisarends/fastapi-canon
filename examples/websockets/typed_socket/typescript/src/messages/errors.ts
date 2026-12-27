import { forOperation } from "../problems.js";

export type HealthProblem = never;
export const withHealthErrors = forOperation<HealthProblem>();
