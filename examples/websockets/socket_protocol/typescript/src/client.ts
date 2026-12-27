import { makeContext, type ClientOptions } from "./context.ts";
import { CalculatorClient as CalculatorClientFeature } from "./calculator/client.ts";

export interface CalculatorClient extends AsyncDisposable {
  readonly calculator: CalculatorClientFeature;
  close(): Promise<void>;
}

export function createClient(config: ClientOptions): CalculatorClient {
  const ctx = makeContext(config, createClient);
  return {
    calculator: new CalculatorClientFeature(ctx),
    close: ctx.close,
    [Symbol.asyncDispose]: ctx.close,
  };
}
