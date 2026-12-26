import { Resource } from "../context.js";
import { operations } from "../problems.js";
import type * as M from "../models.js";
import type { WebSocketClient } from "../runtime/websocket/client.js";
import { sockets } from "../runtime/websocket/sockets.js";
import type { WebSocketRequestOptions } from "../runtime/websocket/core.js";

export class BrowserApi extends Resource {
  readonly screencast = new BrowserScreencastApi(this);
  readonly tabs = new BrowserTabsApi(this);

  /**
   * Proxy the Chrome DevTools Protocol unchanged.
   *
   * WebSocket browser.cdp
   */
  cdp(
    ...args: Parameters<WebSocketClient["browser"]["cdp"]>
  ): ReturnType<WebSocketClient["browser"]["cdp"]> {
    return Resource.context(this).websocket().then(
      (c) => c.browser.cdp(...args),
    );
  }

  /** URL of the WebSocket browser.cdp, for a connection you own */
  cdpUrl(): string {
    return Resource.socketUrl(this, sockets.browserCdp);
  }
}

export class BrowserScreencastApi extends Resource {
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
  readonly start = Object.assign((
    params: M.BrowserScreencastStartParams = {},
    options?: WebSocketRequestOptions,
  ): Promise<void> => {
    return Resource.context(this).websocket().then(
      (c) => c.browser.screencast.start(params, options),
    );
  }, { problemFrom: operations.BrowserScreencastStartProblem });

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

export class BrowserTabsApi extends Resource {
  /**
   * Open a browser tab.
   *
   * WebSocket browser.tabs.open
   */
  readonly open = Object.assign((
    params: M.BrowserTabsOpenParams,
    options?: WebSocketRequestOptions,
  ): Promise<M.Tab> => {
    return Resource.context(this).websocket().then(
      (c) => c.browser.tabs.open(params, options),
    );
  }, { problemFrom: operations.BrowserTabsOpenProblem });
}
