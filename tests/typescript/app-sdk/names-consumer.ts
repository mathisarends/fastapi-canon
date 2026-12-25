import { createClient } from "@example/api";

const api = createClient({ baseUrl: "https://example.com" });
const input = { value: { test: 1 } };
async function check(): Promise<Record<string, number>> {
  await api.record.read(input);
  await api.promise.read(input);
  return api.index.read(input);
}
await check();
await api.close();
