import { ChannelId, createClient } from "@example/api";
import type { ChannelId as ModelId } from "@example/api/models";

export async function current(api: ReturnType<typeof createClient>) {
  const id: ModelId = await api.channels.current();
  const parsed: ChannelId = ChannelId.parse("main");
  // @ts-expect-error An inline WebSocket result retains its brand.
  const raw: typeof id = "main";
  return id === parsed;
}
