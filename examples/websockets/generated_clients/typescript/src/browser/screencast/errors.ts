import { forOperation } from "../../problems.js";

export type StartProblem = never;
export const withStartErrors = forOperation<StartProblem>();
