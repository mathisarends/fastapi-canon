import type { Echo, Record as PublicRecord } from "@example/api/wire";
import {
  createClient,
  HttpTimeoutError,
  TransportError,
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
  const echo = await api.wire.encode({ itemId: "a", xId: "b", pageSize: 1 });
  const point: string | undefined = echo.coordinates?.pointXY;
  await api.wire.encode({
    itemId: "a",
    xId: "b",
    proto: "c",
    _toString: point ?? "",
  });
  // @ts-expect-error Query parameters sit beside path parameters.
  await api.wire.encode({ itemId: "a", xId: "b", query: { pageSize: 1 } });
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
  const limited = createClient({
    baseUrl: "https://example.test",
    timeoutMs: 15_000,
    auth: {
      onCredentialsExpired: async ({ client, signal }) => {
        const renewed: Echo = await client.wire.shared({ signal });
        return renewed !== undefined;
      },
    },
  });
  await limited.wire.shared({ timeoutMs: null });
  const timeout: TransportError = new HttpTimeoutError(3_000);
  void timeout;
  const read: PublicRecord = { id: 42 };
  // @ts-expect-error Read models omit write-only properties.
  void read.secret;
  return result;
}
