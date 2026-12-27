import { Resource } from "../context.js";
import type * as M from "../transport/contracts.js";
import {
  withCreateErrors,
  withDeleteErrors,
  withListErrors,
  withUpdatedErrors,
} from "./errors.js";
import type {
  WebSocketRequestOptions,
  WebSocketStream,
} from "../transport/websocket/core.js";

export class TasksClient extends Resource {
  /**
   * Create a task.
   *
   * WebSocket tasks.create
   */
  readonly create = withCreateErrors((
    params: M.TasksCreateParams,
    options?: WebSocketRequestOptions,
  ): Promise<M.Task> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.create(params, options),
    );
  });

  /**
   * Delete a task.
   *
   * WebSocket tasks.delete
   */
  readonly delete = withDeleteErrors((
    params: M.TasksDeleteParams,
    options?: WebSocketRequestOptions,
  ): Promise<boolean> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.delete(params, options),
    );
  });

  /**
   * List all tasks.
   *
   * WebSocket tasks.list
   */
  readonly list = withListErrors((
    options?: WebSocketRequestOptions,
  ): Promise<M.TaskList> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.list(options),
    );
  });

  /**
   * Stream task updates.
   *
   * WebSocket tasks.updated
   */
  readonly updated = withUpdatedErrors((
    options?: {
      readonly signal?: AbortSignal;
      readonly onReopen?: () => void | Promise<void>;
    },
  ): Promise<WebSocketStream<M.TaskUpdated>> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.updated(options),
    );
  });
}
