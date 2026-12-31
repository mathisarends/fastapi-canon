import { Resource } from "../context.ts";
import type { Task, TaskUpdated } from "./events.ts";
import type {
  TaskList,
  TasksCreateParams,
  TasksDeleteParams,
} from "./models.ts";
import type {
  WebSocketRequestOptions,
  WebSocketStream,
} from "../transport/websocket/core.ts";

export class TasksClient extends Resource {
  /**
   * Create a task.
   *
   * WebSocket tasks.create
   */
  readonly create = (
    params: TasksCreateParams,
    options?: WebSocketRequestOptions,
  ): Promise<Task> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.create(params, options),
    );
  };

  /**
   * Delete a task.
   *
   * WebSocket tasks.delete
   */
  readonly delete = (
    params: TasksDeleteParams,
    options?: WebSocketRequestOptions,
  ): Promise<boolean> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.delete(params, options),
    );
  };

  /**
   * List all tasks.
   *
   * WebSocket tasks.list
   */
  readonly list = (options?: WebSocketRequestOptions): Promise<TaskList> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.list(options),
    );
  };

  /**
   * Stream task updates.
   *
   * WebSocket tasks.updated
   */
  readonly updated = (
    options?: {
      readonly signal?: AbortSignal;
      readonly onReopen?: () => void | Promise<void>;
    },
  ): Promise<WebSocketStream<TaskUpdated>> => {
    return Resource.context(this).websocket().then(
      (c) => c.tasks.updated(options),
    );
  };
}
