import type { JobsUpdatesParams } from "@example/api/jobs";
import type { TerminalInput } from "@example/api/terminal";
import {
  createClient,
  WebSocketError,
  type WebSocketConnectOptions,
  type ClientTransport,
  type WebSocketAdapter,
  type WebSocketRequestOptions,
  type TerminalIOFrame,
} from "@example/api";

export async function useTerminal(
  api: ReturnType<typeof createClient>,
  options: WebSocketConnectOptions,
) {
  await using other = createClient({ baseUrl: "https://example.test" });
  await other.health();
  await api.jobs.signal();
  for await (const tick of api.ticks()) void tick.data;
  await api.ping();
  // @ts-expect-error Tags have no effect on a client's namespaces.
  void api.service;
  // @ts-expect-error Unqualified WebSocket operations live on the client.
  void api.websocket;
  await using terminal = await api.terminal.connect(options);
  const request: WebSocketRequestOptions = {};
  const input: TerminalInput = { data: "ls" };
  const streamOptions = { signal: new AbortController().signal, onReopen: () => {} };
  const params: JobsUpdatesParams = { prefix: "running" };
  const jobs: Promise<string[]> = api.jobs.list(request);
  const updates: AsyncIterable<TerminalIOFrame> = await api.jobs.updates(params, streamOptions);
  const output: AsyncIterable<TerminalIOFrame> = await terminal.output(streamOptions);
  const write: Promise<string> = terminal.write(input, request);
  const rejected = terminal.write.problemFrom(null)?.issues[0]?.field;
  rejected satisfies "data" | null | undefined;
  // @ts-expect-error Output takes no input and declares no problems.
  void terminal.output.problemFrom;
  await api.jobs.updates();
  const echoed: string = await terminal.write({ data: "ls" });
  const tabs: number = await terminal.tabs.count();
  const history: string[] = await api.terminal.history();
  const state: "connecting" | "connected" | "reconnecting" | "closed" =
    terminal.state;
  // @ts-expect-error Session operations run only on their own connection.
  void api.terminal.write;
  return { echoed, tabs, history, state, lost: WebSocketError };
}

export function injected(transport: ClientTransport) {
  const websocket: WebSocketAdapter = { transports: transport };
  return createClient({ baseUrl: "https://example.test", websocket });
}
