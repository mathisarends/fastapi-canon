import { Resource } from "../context.js";
import { operations } from "../problems.js";
import type { WebSocketClient } from "../runtime/websocket/client.js";
import { sockets } from "../runtime/websocket/sockets.js";
import type { WebSocketRequestOptions } from "../runtime/websocket/core.js";

export class MessagesApi extends Resource {
  /** WebSocket messages.health */
  readonly health = Object.assign((
    options?: WebSocketRequestOptions,
  ): Promise<boolean> => {
    return Resource.context(this).websocket().then(
      (c) => c.messages.health(options),
    );
  }, { problemFrom: operations.MessagesHealthProblem });

  /** WebSocket messages.ping */
  ping(
    ...args: Parameters<WebSocketClient["messages"]["ping"]>
  ): ReturnType<WebSocketClient["messages"]["ping"]> {
    return Resource.context(this).websocket().then(
      (c) => c.messages.ping(...args),
    );
  }

  /** URL of the WebSocket messages.ping, for a connection you own */
  pingUrl(): string {
    return Resource.socketUrl(this, sockets.messagesPing);
  }

  /** WebSocket messages.session */
  session(
    ...args: Parameters<WebSocketClient["messages"]["session"]>
  ): ReturnType<WebSocketClient["messages"]["session"]> {
    return Resource.context(this).websocket().then(
      (c) => c.messages.session(...args),
    );
  }

  /** URL of the WebSocket messages.session, for a connection you own */
  sessionUrl(): string {
    return Resource.socketUrl(this, sockets.messagesSession);
  }
}
