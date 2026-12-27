import type { Task } from "./events.js";

export type TaskList = {
  tasks: Task[];
};

export type TasksCreateParams = {
  title: string;
};

export type TasksDeleteParams = {
  taskId: string;
};
