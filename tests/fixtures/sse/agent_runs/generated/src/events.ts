export type RunCompleted = {
  runId: string;
  type: "run.completed";
};

export type RunEvent = RunStarted | TokenDelta | RunCompleted | RunFailed;

export type RunFailed = {
  message: string;
  type: "run.failed";
};

export type RunStarted = {
  runId: string;
  type: "run.started";
};

export type TokenDelta = {
  text: string;
  type: "token.delta";
};
