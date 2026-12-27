import { Resource } from "../context.js";
import type { WebSocketClient } from "../transport/websocket/client.js";
import { sockets } from "../transport/websocket/sockets.js";
import { withOperationsErrors } from "./errors.js";
import type { WebSocketRequestOptions } from "../transport/websocket/core.js";

export class CalculatorClient extends Resource {
  /**
   * List the operations the calc protocol supports.
   *
   * WebSocket calculator.operations
   */
  readonly operations = withOperationsErrors((
    options?: WebSocketRequestOptions,
  ): Promise<string[]> => {
    return Resource.context(this).websocket().then(
      (c) => c.calculator.operations(options),
    );
  });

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
