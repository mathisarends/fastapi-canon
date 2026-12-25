export type BrowserScreencastStartParams = {
  quality?: number;
};
export type BrowserTabsOpenParams = {
  url: string;
};
export type Tab = {
  id: string;
  url: string;
};
export type Task = {
  done?: boolean;
  id: string;
  title: string;
};
export type TaskList = {
  tasks: Task[];
};
export type TaskUpdated = {
  task: Task;
};
export type TasksCreateParams = {
  title: string;
};
export type TasksDeleteParams = {
  taskId: string;
};
