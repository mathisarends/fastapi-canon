import { createClient } from "@example/api";
import type { Opened, SessionEvent } from "@example/api/sessions";

export async function latest(api: ReturnType<typeof createClient>) {
  const session: Opened = await api.sessions.latest();
  // Each member requires its tag, so the union narrows by it.
  const event: Extract<SessionEvent, { type: "opened" }> = session;
  // @ts-expect-error The server always sends the tag.
  const untagged: Opened = { id: "session-1" };
  return { event, untagged };
}
