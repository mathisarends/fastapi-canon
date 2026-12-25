import { Resource } from "../context.js";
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
  create(
    params: M.TasksCreateParams,
    options?: WebSocketRequestOptions,
  ): Promise<M.Task> {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.create(params, options),
    );
  }

  /**
   * Delete a task.
   *
   * WebSocket tasks.delete
   */
  delete(
    params: M.TasksDeleteParams,
    options?: WebSocketRequestOptions,
  ): Promise<boolean> {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.delete(params, options),
    );
  }

  /**
   * List all tasks.
   *
   * WebSocket tasks.list
   */
  list(options?: WebSocketRequestOptions): Promise<M.TaskList> {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.list(options),
    );
  }

  /**
   * Stream task updates.
   *
   * WebSocket tasks.updated
   */
  updated(
    options?: {
      readonly signal?: AbortSignal;
      readonly onReopen?: () => void | Promise<void>;
    },
  ): Promise<WebSocketStream<M.TaskUpdated>> {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.updated(options),
    );
  }
}
