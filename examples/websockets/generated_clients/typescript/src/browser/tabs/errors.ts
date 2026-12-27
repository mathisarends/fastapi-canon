import { forOperation } from "../../problems.js";

export type OpenProblem = never;
export const withOpenErrors = forOperation<OpenProblem>();
