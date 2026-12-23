import {
  createClient,
  WebSocketClientError,
  type WebSocketConnectOptions,
} from "@example/api";

export async function useTerminal(
  api: ReturnType<typeof createClient>,
  options: WebSocketConnectOptions,
) {
  await using terminal = await api.terminal.connect(options);
  const echoed: string = await terminal.write({ data: "ls" });
  const tabs: number = await terminal.tabs.count();
  const history: string[] = await api.terminal.history();
  const state: "connecting" | "connected" | "reconnecting" | "closed" =
    terminal.state;
  // @ts-expect-error Session operations run only on their own connection.
  void api.terminal.write;
  return { echoed, tabs, history, state, lost: WebSocketClientError };
}
