import { createClient } from "@example/api";
import { ChannelId } from "@example/api/channels";
import type { ChannelId as ModelId } from "@example/api/channels";

export async function current(api: ReturnType<typeof createClient>) {
  const id: ModelId = await api.channels.current();
  const parsed: ChannelId = ChannelId.parse("main");
  // @ts-expect-error An inline WebSocket result retains its brand.
  const raw: typeof id = "main";
  return id === parsed;
}
