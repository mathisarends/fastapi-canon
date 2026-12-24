export interface ViewerVideoStats {
  readonly framesDecoded: number | undefined;
  readonly framesPerSecond: number | undefined;
  readonly width: number | undefined;
  readonly height: number | undefined;
  readonly codec: string | undefined;
  readonly relayed: boolean | undefined;
  readonly roundTripMs: number | undefined;
  readonly megabitsPerSecond: number | undefined;
  readonly bufferMs: number | undefined;
  readonly decodeMs: number | undefined;
}

export interface VideoReceiver {
  /** Wait for a decoded frame on the primary video track, independently of rendering. */
  waitForFirstFrame(options?: {
    timeoutMs?: number;
    signal?: AbortSignal;
  }): Promise<void>;
  /** Sample the primary video track. Rates and averages span consecutive samples. */
  videoStats(): Promise<ViewerVideoStats | undefined>;
}

export function checkTimeout(timeoutMs: number) {
  if (
    !Number.isFinite(timeoutMs) ||
    timeoutMs <= 0 ||
    timeoutMs > 2_147_483_647
  )
    throw new RangeError("timeoutMs must be a positive timer duration");
}

export function videoReceiver(
  peer: RTCPeerConnection,
  track: MediaStreamTrack,
  lifetime: AbortSignal,
  defaultTimeoutMs: number,
): VideoReceiver {
  let previous: RTCInboundRtpStreamStats | undefined;

  return {
    async waitForFirstFrame({ timeoutMs = defaultTimeoutMs, signal } = {}) {
      checkTimeout(timeoutMs);
      const stop = signal ? AbortSignal.any([lifetime, signal]) : lifetime;
      stop.throwIfAborted();
      if (track.kind !== "video")
        throw new DOMException(
          "The viewer has no video track",
          "NotSupportedError",
        );

      return new Promise<void>((resolve, reject) => {
        let retry: ReturnType<typeof setTimeout> | undefined;
        const timer = setTimeout(
          () =>
            fail(
              new DOMException(
                "No video frame decoded in time",
                "TimeoutError",
              ),
            ),
          timeoutMs,
        );
        const abort = () => fail(stop.reason);
        stop.addEventListener("abort", abort, { once: true });

        let done = false;
        function finish() {
          done = true;
          clearTimeout(timer);
          clearTimeout(retry);
          stop.removeEventListener("abort", abort);
        }
        function fail(error: unknown) {
          finish();
          reject(error);
        }
        async function poll() {
          const report = await peer.getStats(track);
          if (done) return;
          if ((inboundVideo(report)?.framesDecoded ?? 0) > 0) {
            finish();
            resolve();
          } else retry = setTimeout(() => poll().catch(fail), 100);
        }
        poll().catch(fail);
      });
    },

    async videoStats() {
      lifetime.throwIfAborted();
      if (track.kind !== "video") return undefined;
      const report = await peer.getStats(track);
      lifetime.throwIfAborted();
      const video = inboundVideo(report);
      if (!video) return undefined;
      const before = previous?.id === video.id ? previous : undefined;
      previous = video;
      const codec = video.codecId && report.get(video.codecId);
      const pair = selectedPair(report, video.transportId);
      return {
        framesDecoded: video.framesDecoded,
        framesPerSecond: video.framesPerSecond,
        width: video.frameWidth,
        height: video.frameHeight,
        codec: codec?.mimeType?.replace(/^video\//i, ""),
        relayed: pair && isRelayed(report, pair),
        roundTripMs:
          pair?.currentRoundTripTime === undefined
            ? undefined
            : pair.currentRoundTripTime * 1000,
        megabitsPerSecond: average(
          video.bytesReceived,
          before?.bytesReceived,
          video.timestamp,
          before?.timestamp,
          0.008,
        ),
        bufferMs: average(
          video.jitterBufferDelay,
          before?.jitterBufferDelay,
          video.jitterBufferEmittedCount,
          before?.jitterBufferEmittedCount,
          1000,
        ),
        decodeMs: average(
          video.totalDecodeTime,
          before?.totalDecodeTime,
          video.framesDecoded,
          before?.framesDecoded,
          1000,
        ),
      };
    },
  };
}

function inboundVideo(
  report: RTCStatsReport,
): RTCInboundRtpStreamStats | undefined {
  for (const entry of report.values())
    if (entry.type === "inbound-rtp" && entry.kind === "video") return entry;
  return undefined;
}

function selectedPair(
  report: RTCStatsReport,
  transportId?: string,
): RTCIceCandidatePairStats | undefined {
  const selected =
    transportId && report.get(transportId)?.selectedCandidatePairId;
  if (selected) return report.get(selected);
  for (const entry of report.values())
    if (entry.type === "candidate-pair" && entry.nominated) return entry;
  return undefined;
}

function isRelayed(report: RTCStatsReport, pair: RTCIceCandidatePairStats) {
  const local = report.get(pair.localCandidateId)?.candidateType;
  const remote = report.get(pair.remoteCandidateId)?.candidateType;
  if (local === "relay" || remote === "relay") return true;
  return local && remote ? false : undefined;
}

function average(
  total: number | undefined,
  previous: number | undefined,
  count: number | undefined,
  before: number | undefined,
  factor: number,
): number | undefined {
  if (
    total === undefined ||
    previous === undefined ||
    total < previous ||
    count === undefined ||
    before === undefined ||
    count <= before
  )
    return undefined;
  return ((total - previous) * factor) / (count - before);
}
