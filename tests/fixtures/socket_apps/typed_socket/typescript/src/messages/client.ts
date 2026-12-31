import { Resource } from "../context.ts";
import type { WebSocketClient } from "../transport/websocket/client.ts";
import { sockets } from "../transport/websocket/sockets.ts";
import type { WebSocketRequestOptions } from "../transport/websocket/core.ts";

export class MessagesClient extends Resource {
  /** WebSocket messages.health */
  readonly health = (options?: WebSocketRequestOptions): Promise<boolean> => {
    return Resource.context(this).websocket().then(
      (c) => c.messages.health(options),
    );
  };

  /** WebSocket messages.ping */
  readonly ping = (
    ...args: Parameters<WebSocketClient["messages"]["ping"]>
  ): ReturnType<WebSocketClient["messages"]["ping"]> => {
    return Resource.context(this).websocket().then(
      (c) => c.messages.ping(...args),
    );
  };

  /** URL of the WebSocket messages.ping, for a connection you own */
  readonly pingUrl = (): string => {
    return Resource.socketUrl(this, sockets.messagesPing);
  };

  /** WebSocket messages.session */
  readonly session = (
    ...args: Parameters<WebSocketClient["messages"]["session"]>
  ): ReturnType<WebSocketClient["messages"]["session"]> => {
    return Resource.context(this).websocket().then(
      (c) => c.messages.session(...args),
    );
  };

  /** URL of the WebSocket messages.session, for a connection you own */
  readonly sessionUrl = (): string => {
    return Resource.socketUrl(this, sockets.messagesSession);
  };
}
