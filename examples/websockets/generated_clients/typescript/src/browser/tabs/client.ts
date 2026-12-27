import { Resource } from "../../context.js";
import type * as M from "../../transport/contracts.js";
import { withOpenErrors } from "./errors.js";
import type { WebSocketRequestOptions } from "../../transport/websocket/core.js";

export class TabsClient extends Resource {
  /**
   * Open a browser tab.
   *
   * WebSocket browser.tabs.open
   */
  readonly open = withOpenErrors((
    params: M.BrowserTabsOpenParams,
    options?: WebSocketRequestOptions,
  ): Promise<M.Tab> => {
    return Resource.context(this).websocket().then(
      (c) => c.browser.tabs.open(params, options),
    );
  });
}
