import { forOperation } from "../problems.js";

export type CreateProblem = never;
export const withCreateErrors = forOperation<CreateProblem>();

export type DeleteProblem = never;
export const withDeleteErrors = forOperation<DeleteProblem>();

export type ListProblem = never;
export const withListErrors = forOperation<ListProblem>();

export type UpdatedProblem = never;
export const withUpdatedErrors = forOperation<UpdatedProblem>();
