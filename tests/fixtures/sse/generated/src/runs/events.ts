export type RunFailed = {
  reason: string;
  type: "run.failed";
};

export type RunUpdate = TokenDelta | RunFailed;

export type TokenDelta = {
  tokenText: string;
  type: "token.delta";
};
