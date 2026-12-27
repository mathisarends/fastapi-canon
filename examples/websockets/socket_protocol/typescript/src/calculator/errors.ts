import { forOperation } from "../problems.js";

export type OperationsProblem = never;
export const withOperationsErrors = forOperation<OperationsProblem>();
