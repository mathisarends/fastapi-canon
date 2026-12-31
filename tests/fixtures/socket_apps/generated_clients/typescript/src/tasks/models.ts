import type { Task } from "./events.ts";

export type TaskList = {
  tasks: Task[];
};

export type TasksCreateParams = {
  title: string;
};

export type TasksDeleteParams = {
  taskId: string;
};
