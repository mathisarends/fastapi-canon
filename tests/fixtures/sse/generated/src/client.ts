import { makeContext, type ClientOptions } from "./context.js";
import { Root } from "./operations.js";

export interface Client extends AsyncDisposable {
  readonly nestedEvents: Root["nestedEvents"];
  close(): Promise<void>;
}

export function createClient(config: ClientOptions): Client {
  const ctx = makeContext(config, createClient);
  const root = new Root(ctx);
  return {
    nestedEvents: root.nestedEvents,
    close: ctx.close,
    [Symbol.asyncDispose]: ctx.close,
  };
}
