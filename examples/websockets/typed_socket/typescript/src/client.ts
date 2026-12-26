import { makeContext, type ClientOptions } from "./context.js";
import { MessagesApi } from "./namespaces/messages.js";

export interface TypedSocketClient extends AsyncDisposable {
  readonly messages: MessagesApi;
  close(): Promise<void>;
}

export function createClient(config: ClientOptions): TypedSocketClient {
  const ctx = makeContext(config, createClient);
  return {
    messages: new MessagesApi(ctx),
    close: ctx.close,
    [Symbol.asyncDispose]: ctx.close,
  };
}
