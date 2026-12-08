import {
  createClient,
  type Echo,
  type Record as PublicRecord,
} from "@example/api";

export async function upload(
  api: ReturnType<typeof createClient>,
  file: Blob,
): Promise<Echo> {
  const result = await api.wire.body({
    body: { contentType: "multipart/form-data", value: { file, tag: ["one"] } },
  });
  await api.wire.body({
    // @ts-expect-error Multipart file inputs need binary data.
    body: { contentType: "multipart/form-data", value: { file: "x" } },
  });
  // @ts-expect-error The body cannot be omitted.
  await api.wire.body();
  // @ts-expect-error A path argument is required.
  await api.wire.result({});
  await api.wire.encode({ item_id: "a", "X-ID": "b", page_size: 1 });
  // @ts-expect-error Query parameters sit beside path parameters.
  await api.wire.encode({ item_id: "a", "X-ID": "b", query: { page_size: 1 } });
  // @ts-expect-error Application contracts without WebRTC have no RTC configuration.
  createClient({ baseUrl: "https://example.test", rtc: {} });
  await api.wire.body({
    body: {
      contentType: "application/vnd.test+json",
      value: { secret: "test" },
    },
  });
  await api.wire.body({
    // @ts-expect-error A write-only field is required on the input side.
    body: { contentType: "application/vnd.test+json", value: { id: 42 } },
  });
  const read: PublicRecord = { id: 42 };
  // @ts-expect-error Read models omit write-only properties.
  void read.secret;
  return result;
}
