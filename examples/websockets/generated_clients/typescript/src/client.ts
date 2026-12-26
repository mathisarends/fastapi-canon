import { makeContext, type ClientOptions } from "./context.js";
import { BrowserApi } from "./namespaces/browser.js";
import { TasksApi } from "./namespaces/tasks.js";

export interface AutomationClient extends AsyncDisposable {
  readonly browser: BrowserApi;
  readonly tasks: TasksApi;
  close(): Promise<void>;
}

export function createClient(config: ClientOptions): AutomationClient {
  const ctx = makeContext(config, createClient);
  return {
    browser: new BrowserApi(ctx),
    tasks: new TasksApi(ctx),
    close: ctx.close,
    [Symbol.asyncDispose]: ctx.close,
  };
}
