import { Resource } from "../../context.ts";
import type { WebSocketClient } from "../../transport/websocket/client.ts";
import type { BrowserScreencastStartParams } from "./models.ts";
import type { WebSocketRequestOptions } from "../../transport/websocket/core.ts";

export class ScreencastClient extends Resource {
  /**
   * Receive frames while sending input events back.
   *
   * WebSocket browser.screencast.control
   */
  readonly control = (
    ...args: Parameters<WebSocketClient["browser"]["screencast"]["control"]>
  ): ReturnType<WebSocketClient["browser"]["screencast"]["control"]> => {
    return Resource.context(this).websocket().then(
      (c) => c.browser.screencast.control(...args),
    );
  };

  /**
   * Raw screencast frames as binary WebSocket messages.
   *
   * WebSocket browser.screencast.frames
   */
  readonly frames = (
    ...args: Parameters<WebSocketClient["browser"]["screencast"]["frames"]>
  ): ReturnType<WebSocketClient["browser"]["screencast"]["frames"]> => {
    return Resource.context(this).websocket().then(
      (c) => c.browser.screencast.frames(...args),
    );
  };

  /**
   * Start the browser screencast.
   *
   * WebSocket browser.screencast.start
   */
  readonly start = (
    params: BrowserScreencastStartParams = {},
    options?: WebSocketRequestOptions,
  ): Promise<void> => {
    return Resource.context(this).websocket().then(
      (c) => c.browser.screencast.start(params, options),
    );
  };

  /**
   * Upload a recorded screencast as binary WebSocket messages.
   *
   * WebSocket browser.screencast.upload
   */
  readonly upload = (
    ...args: Parameters<WebSocketClient["browser"]["screencast"]["upload"]>
  ): ReturnType<WebSocketClient["browser"]["screencast"]["upload"]> => {
    return Resource.context(this).websocket().then(
      (c) => c.browser.screencast.upload(...args),
    );
  };
}
