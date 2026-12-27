import { makeContext, type ClientOptions } from "./context.js";
import { Root } from "./operations.js";

export interface Client extends AsyncDisposable {
  readonly streamPrompt: Root["streamPrompt"];
  readonly streamRunEvents: Root["streamRunEvents"];
  close(): Promise<void>;
}

export function createClient(config: ClientOptions): Client {
  const ctx = makeContext(config, createClient);
  const root = new Root(ctx);
  return {
    streamPrompt: root.streamPrompt,
    streamRunEvents: root.streamRunEvents,
    close: ctx.close,
    [Symbol.asyncDispose]: ctx.close,
  };
}
