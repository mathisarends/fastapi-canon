import { Resource } from "../context.ts";
import type { WebSocketClient } from "../transport/websocket/client.ts";
import { sockets } from "../transport/websocket/sockets.ts";
import type { WebSocketRequestOptions } from "../transport/websocket/core.ts";

export class CalculatorClient extends Resource {
  /**
   * List the operations the calc protocol supports.
   *
   * WebSocket calculator.operations
   */
  readonly operations = (
    options?: WebSocketRequestOptions,
  ): Promise<string[]> => {
    return Resource.context(this).websocket().then(
      (c) => c.calculator.operations(options),
    );
  };

  /**
   * Evaluate calc commands.
   *
   * WebSocket calculator.session
   */
  readonly session = (
    ...args: Parameters<WebSocketClient["calculator"]["session"]>
  ): ReturnType<WebSocketClient["calculator"]["session"]> => {
    return Resource.context(this).websocket().then(
      (c) => c.calculator.session(...args),
    );
  };

  /** URL of the WebSocket calculator.session, for a connection you own */
  readonly sessionUrl = (): string => {
    return Resource.socketUrl(this, sockets.calculatorSession);
  };
}
