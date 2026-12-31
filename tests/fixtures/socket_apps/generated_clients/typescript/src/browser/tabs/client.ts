import { Resource } from "../../context.ts";
import type { BrowserTabsOpenParams, Tab } from "./models.ts";
import type { WebSocketRequestOptions } from "../../transport/websocket/core.ts";

export class TabsClient extends Resource {
  /**
   * Open a browser tab.
   *
   * WebSocket browser.tabs.open
   */
  readonly open = (
    params: BrowserTabsOpenParams,
    options?: WebSocketRequestOptions,
  ): Promise<Tab> => {
    return Resource.context(this).websocket().then(
      (c) => c.browser.tabs.open(params, options),
    );
  };
}
