import { makeContext, type ClientOptions } from "./context.js";
import { CalculatorApi } from "./namespaces/calculator.js";

export interface CalculatorClient extends AsyncDisposable {
  readonly calculator: CalculatorApi;
  close(): Promise<void>;
}

export function createClient(config: ClientOptions): CalculatorClient {
  const ctx = makeContext(config, createClient);
  return {
    calculator: new CalculatorApi(ctx),
    close: ctx.close,
    [Symbol.asyncDispose]: ctx.close,
  };
}
