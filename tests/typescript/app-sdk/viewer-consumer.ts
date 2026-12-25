import {
  createClient,
  type ViewerSession,
  type ViewerVideoStats,
} from "./dist/index.js";

const api = createClient({ baseUrl: "/" });

async function watch(video: HTMLVideoElement, signal: AbortSignal) {
  const session: ViewerSession = await api.cameras.watch({
    camera_id: 42,
    quality: "hd",
  });
  video.srcObject = session.stream;
  await session.waitForFirstFrame({ timeoutMs: 5000, signal });
  const sample: ViewerVideoStats | undefined = await session.videoStats();
  await session.close();

  await using viewer = await api.sessions.video(
    { session_id: "s1" },
    {
      signal,
      iceTransportPolicy: "relay",
      timeoutMs: 10000,
      onTrack({ receiver }) {
        receiver.jitterBufferTarget = 0;
      },
    },
  );
  const stats: RTCStatsReport = await viewer.getStats();
  const track: MediaStreamTrack = viewer.track;
  const receiver: RTCRtpReceiver = viewer.receiver;
  const state: RTCPeerConnectionState = viewer.state;
  const { closeCode, reason } = await viewer.closed;
  await using audio = await api.cameras.listen({ signal });
  return {
    track,
    receiver,
    stats,
    sample,
    state,
    closeCode,
    reason,
    tracks: viewer.tracks,
    receivers: viewer.receivers,
  };
}

// @ts-expect-error Path arguments are required.
void api.sessions.video();
// @ts-expect-error Camera IDs are numbers.
void api.cameras.watch({ camera_id: "42", quality: "hd" });
// @ts-expect-error Quality is required.
void api.cameras.watch({ camera_id: 42 });
// @ts-expect-error Only the declared qualities are accepted.
void api.cameras.watch({ camera_id: 42, quality: "high" });
// @ts-expect-error Transport options are separate from path parameters.
void api.sessions.video({ session_id: "s1", signal: AbortSignal.abort() });
