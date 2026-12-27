import { Resource } from "../../context.js";
import type * as M from "../../transport/contracts.js";
import type { WebSocketClient } from "../../transport/websocket/client.js";
import { withStartErrors } from "./errors.js";
import type { WebSocketRequestOptions } from "../../transport/websocket/core.js";

export class ScreencastClient extends Resource {
  /**
   * Receive frames while sending input events back.
   *
   * WebSocket browser.screencast.control
   */
  control(
    ...args: Parameters<WebSocketClient["browser"]["screencast"]["control"]>
  ): ReturnType<WebSocketClient["browser"]["screencast"]["control"]> {
    return Resource.context(this).websocket().then(
      (c) => c.browser.screencast.control(...args),
    );
  }

  /**
   * Raw screencast frames as binary WebSocket messages.
   *
   * WebSocket browser.screencast.frames
   */
  frames(
    ...args: Parameters<WebSocketClient["browser"]["screencast"]["frames"]>
  ): ReturnType<WebSocketClient["browser"]["screencast"]["frames"]> {
    return Resource.context(this).websocket().then(
      (c) => c.browser.screencast.frames(...args),
    );
  }

  /**
   * Start the browser screencast.
   *
   * WebSocket browser.screencast.start
   */
  readonly start = withStartErrors((
    params: M.BrowserScreencastStartParams = {},
    options?: WebSocketRequestOptions,
  ): Promise<void> => {
    return Resource.context(this).websocket().then(
      (c) => c.browser.screencast.start(params, options),
    );
  });

  /**
   * Upload a recorded screencast as binary WebSocket messages.
   *
   * WebSocket browser.screencast.upload
   */
  upload(
    ...args: Parameters<WebSocketClient["browser"]["screencast"]["upload"]>
  ): ReturnType<WebSocketClient["browser"]["screencast"]["upload"]> {
    return Resource.context(this).websocket().then(
      (c) => c.browser.screencast.upload(...args),
    );
  }
}
