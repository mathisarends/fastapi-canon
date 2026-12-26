import { Resource } from "../context.js";
import { operations } from "../problems.js";
import type * as M from "../models.js";
import type {
  WebSocketRequestOptions,
  WebSocketStream,
} from "../runtime/websocket/core.js";

export class TasksApi extends Resource {
  /**
   * Create a task.
   *
   * WebSocket tasks.create
   */
  readonly create = Object.assign((
    params: M.TasksCreateParams,
    options?: WebSocketRequestOptions,
  ): Promise<M.Task> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.create(params, options),
    );
  }, { problemFrom: operations.TasksCreateProblem });

  /**
   * Delete a task.
   *
   * WebSocket tasks.delete
   */
  readonly delete = Object.assign((
    params: M.TasksDeleteParams,
    options?: WebSocketRequestOptions,
  ): Promise<boolean> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.delete(params, options),
    );
  }, { problemFrom: operations.TasksDeleteProblem });

  /**
   * List all tasks.
   *
   * WebSocket tasks.list
   */
  readonly list = Object.assign((
    options?: WebSocketRequestOptions,
  ): Promise<M.TaskList> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.list(options),
    );
  }, { problemFrom: operations.TasksListProblem });

  /**
   * Stream task updates.
   *
   * WebSocket tasks.updated
   */
  readonly updated = Object.assign((
    options?: {
      readonly signal?: AbortSignal;
      readonly onReopen?: () => void | Promise<void>;
    },
  ): Promise<WebSocketStream<M.TaskUpdated>> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.updated(options),
    );
  }, { problemFrom: operations.TasksUpdatedProblem });
}
