import { makeContext, type ClientOptions } from "./context.ts";
import { BrowserClient } from "./browser/client.ts";
import { TasksClient } from "./tasks/client.ts";

export interface AutomationClient extends AsyncDisposable {
  readonly browser: BrowserClient;
  readonly tasks: TasksClient;
  close(): Promise<void>;
}

export function createClient(config: ClientOptions): AutomationClient {
  const ctx = makeContext(config, createClient);
  return {
    browser: new BrowserClient(ctx),
    tasks: new TasksClient(ctx),
    close: ctx.close,
    [Symbol.asyncDispose]: ctx.close,
  };
}
