import { makeContext, type ClientOptions } from "./context.js";
import { MessagesClient } from "./messages/client.js";

export interface TypedSocketClient extends AsyncDisposable {
  readonly messages: MessagesClient;
  close(): Promise<void>;
}

export function createClient(config: ClientOptions): TypedSocketClient {
  const ctx = makeContext(config, createClient);
  return {
    messages: new MessagesClient(ctx),
    close: ctx.close,
    [Symbol.asyncDispose]: ctx.close,
  };
}
