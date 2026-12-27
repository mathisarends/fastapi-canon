import { Resource } from "../context.js";
import type { WebSocketClient } from "../transport/websocket/client.js";
import { sockets } from "../transport/websocket/sockets.js";
import { ScreencastClient } from "./screencast/client.js";
import { TabsClient } from "./tabs/client.js";

export class BrowserClient extends Resource {
  readonly screencast = new ScreencastClient(this);
  readonly tabs = new TabsClient(this);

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
