export type Task = {
  done?: boolean;
  id: string;
  title: string;
};

export type TaskUpdated = {
  task: Task;
};
