import { Resource } from "../context.ts";
import type { WebSocketClient } from "../transport/websocket/client.ts";
import { sockets } from "../transport/websocket/sockets.ts";
import { ScreencastClient } from "./screencast/client.ts";
import { TabsClient } from "./tabs/client.ts";

export class BrowserClient extends Resource {
  readonly screencast = new ScreencastClient(this);
  readonly tabs = new TabsClient(this);

  /**
   * Proxy the Chrome DevTools Protocol unchanged.
   *
   * WebSocket browser.cdp
   */
  readonly cdp = (
    ...args: Parameters<WebSocketClient["browser"]["cdp"]>
  ): ReturnType<WebSocketClient["browser"]["cdp"]> => {
    return Resource.context(this).websocket().then(
      (c) => c.browser.cdp(...args),
    );
  };

  /** URL of the WebSocket browser.cdp, for a connection you own */
  readonly cdpUrl = (): string => {
    return Resource.socketUrl(this, sockets.browserCdp);
  };
}
