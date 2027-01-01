import type { createClient } from "@example/api";

export async function save(
  api: ReturnType<typeof createClient>,
  signal: AbortSignal,
): Promise<Blob> {
  const { recordings } = api;
  const response: Response = await recordings.download.stream(
    { recordingId: "one" },
    { signal },
  );
  await response.body?.cancel();
  await recordings.archive.stream();
  // @ts-expect-error A path argument is required.
  await recordings.download.stream();
  // @ts-expect-error Only binary results stream.
  void recordings.title.stream;
  const code: "recording_missing" | "validation_error" | undefined =
    recordings.download.problemFrom(undefined)?.code;
  void code;
  return await recordings.download({ recordingId: "one" }, { signal });
}
