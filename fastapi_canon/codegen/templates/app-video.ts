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
  /** Sample immediately and periodically. A stall ends only this iterator. */
  watchVideo(options?: {
    intervalMs?: number;
    stallTimeoutMs?: number;
    signal?: AbortSignal;
  }): AsyncIterableIterator<ViewerVideoStats>;
}

export function checkTimeout(timeoutMs: number, option = "timeoutMs") {
  if (
    !Number.isFinite(timeoutMs) ||
    timeoutMs <= 0 ||
    timeoutMs > 2_147_483_647
  )
    throw new RangeError(option + " must be a positive timer duration");
}

export function videoReceiver(
  peer: RTCPeerConnection,
  track: MediaStreamTrack,
  lifetime: AbortSignal,
  defaultTimeoutMs: number,
): VideoReceiver {
  let previous: RTCInboundRtpStreamStats | undefined;

  function requireVideo() {
    if (track.kind !== "video")
      throw new DOMException(
        "The viewer has no video track",
        "NotSupportedError",
      );
  }

  return {
    async waitForFirstFrame({ timeoutMs = defaultTimeoutMs, signal } = {}) {
      checkTimeout(timeoutMs);
      const stop = signal ? AbortSignal.any([lifetime, signal]) : lifetime;
      stop.throwIfAborted();
      requireVideo();
      const until = performance.now() + timeoutMs;
      let delay = 0;
      for (;;) {
        const report = await poll(peer, track, stop, delay, until);
        if ((inboundVideo(report)?.framesDecoded ?? 0) > 0) return;
        delay = 100;
      }
    },

    async videoStats() {
      lifetime.throwIfAborted();
      if (track.kind !== "video") return undefined;
      const report = await poll(peer, track, lifetime, 0);
      const video = inboundVideo(report);
      if (!video) return undefined;
      const stats = sample(report, video, previous);
      previous = video;
      return stats;
    },

    watchVideo({ intervalMs = 1000, stallTimeoutMs, signal } = {}) {
      const cancel = new AbortController();
      const stop = AbortSignal.any([
        lifetime,
        cancel.signal,
        ...(signal ? [signal] : []),
      ]);

      async function* watch(): AsyncGenerator<ViewerVideoStats, void> {
        checkTimeout(intervalMs, "intervalMs");
        if (stallTimeoutMs !== undefined)
          checkTimeout(stallTimeoutMs, "stallTimeoutMs");
        requireVideo();
        const stall = stallTimeoutMs ?? Infinity;
        let before: RTCInboundRtpStreamStats | undefined;
        let decoded: RTCInboundRtpStreamStats | undefined;
        let progress = performance.now();
        let due = 0;
        let delay = 0;
        try {
          for (;;) {
            const report = await poll(
              peer,
              track,
              stop,
              delay,
              progress + stall,
            );
            const video = inboundVideo(report);
            const now = performance.now();
            if (video && video.framesDecoded !== undefined) {
              const count =
                decoded?.id === video.id ? (decoded.framesDecoded ?? 0) : 0;
              if (video.framesDecoded > count) progress = now;
              decoded = video;
            }
            if (video && now >= due) {
              const stats = sample(report, video, before);
              before = video;
              yield stats;
              // Time spent in the caller is outside the observation window.
              const resumed = performance.now();
              progress += resumed - now;
              due = resumed + intervalMs;
            }
            // Check for progress even between widely spaced samples.
            const remaining = due - performance.now();
            delay = Math.min(remaining > 0 ? remaining : intervalMs, stall / 2);
          }
        } catch (error) {
          if (cancel.signal.aborted) return;
          if (
            lifetime.aborted &&
            error === lifetime.reason &&
            [1000, 1001].includes(lifetime.reason.closeCode)
          )
            return;
          throw error;
        }
      }

      const iterator = watch();
      return {
        [Symbol.asyncIterator]() {
          return this;
        },
        next: () => iterator.next(),
        return() {
          cancel.abort();
          return iterator.return();
        },
      };
    },
  };
}

async function poll(
  peer: RTCPeerConnection,
  track: MediaStreamTrack,
  signal: AbortSignal,
  delay: number,
  until = Infinity,
): Promise<RTCStatsReport> {
  signal.throwIfAborted();
  let wake: ReturnType<typeof setTimeout> | undefined;
  let timeout: ReturnType<typeof setTimeout> | undefined;
  let abort!: () => void;
  const stopped = new Promise<never>((_, reject) => {
    abort = () => reject(signal.reason);
    signal.addEventListener("abort", abort, { once: true });
    if (Number.isFinite(until)) {
      timeout = setTimeout(
        () =>
          reject(
            new DOMException("No video frame decoded in time", "TimeoutError"),
          ),
        Math.max(0, until - performance.now()),
      );
    }
  });
  try {
    const wakeAt = performance.now() + delay;
    let remaining = delay;
    while (remaining > 0) {
      const next = new Promise<void>((resolve) => {
        wake = setTimeout(resolve, Math.ceil(remaining));
      });
      await Promise.race([next, stopped]);
      signal.throwIfAborted();
      remaining = wakeAt - performance.now();
    }
    const report = await Promise.race([peer.getStats(track), stopped]);
    signal.throwIfAborted();
    return report;
  } finally {
    clearTimeout(wake);
    clearTimeout(timeout);
    signal.removeEventListener("abort", abort);
  }
}

function sample(
  report: RTCStatsReport,
  video: RTCInboundRtpStreamStats,
  previous?: RTCInboundRtpStreamStats,
): ViewerVideoStats {
  const before = previous?.id === video.id ? previous : undefined;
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
