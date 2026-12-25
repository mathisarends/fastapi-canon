import { makeContext, type ClientOptions } from "./context.js";
import { Api as Root } from "./namespaces/_root.js";

export interface Client extends AsyncDisposable {
  readonly streamPrompt: Root["streamPrompt"];
  readonly streamRunEvents: Root["streamRunEvents"];
  close(): Promise<void>;
}

export function createClient(config: ClientOptions): Client {
  const ctx = makeContext(config);
  const root = new Root(ctx);
  return {
    streamPrompt: root.streamPrompt.bind(root),
    streamRunEvents: root.streamRunEvents.bind(root),
    close: ctx.close,
    [Symbol.asyncDispose]: ctx.close,
  };
}
