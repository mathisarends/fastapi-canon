import { Resource } from "../context.js";
import { operations } from "../problems.js";
import type { WebSocketClient } from "../runtime/websocket/client.js";
import { sockets } from "../runtime/websocket/sockets.js";
import type { WebSocketRequestOptions } from "../runtime/websocket/core.js";

export class CalculatorApi extends Resource {
  /**
   * List the operations the calc protocol supports.
   *
   * WebSocket calculator.operations
   */
  readonly operations = Object.assign((
    options?: WebSocketRequestOptions,
  ): Promise<string[]> => {
    return Resource.context(this).websocket().then(
      (c) => c.calculator.operations(options),
    );
  }, { problemFrom: operations.CalculatorOperationsProblem });

  /**
   * Evaluate calc commands.
   *
   * WebSocket calculator.session
   */
  session(
    ...args: Parameters<WebSocketClient["calculator"]["session"]>
  ): ReturnType<WebSocketClient["calculator"]["session"]> {
    return Resource.context(this).websocket().then(
      (c) => c.calculator.session(...args),
    );
  }

  /** URL of the WebSocket calculator.session, for a connection you own */
  sessionUrl(): string {
    return Resource.socketUrl(this, sockets.calculatorSession);
  }
}
