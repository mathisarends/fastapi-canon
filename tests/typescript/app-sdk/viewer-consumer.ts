import { CameraId } from "@example/api/cameras";
import {

  createClient,
  problemCodes,
  type ViewerSession,
  type WebRtcSession,
  type ViewerVideoStats,
} from "./dist/index.js";

const api = createClient({ baseUrl: "/" });

async function watch(video: HTMLVideoElement, signal: AbortSignal) {
  const session: ViewerSession = await api.cameras.watch({
    cameraId: CameraId.parse(42),
    quality: "hd",
  });
  video.srcObject = session.stream;
  await session.waitForFirstFrame({ timeoutMs: 5000, signal });
  const sample: ViewerVideoStats | undefined = await session.videoStats();
  for await (const stats of session.watchVideo({
    intervalMs: 1000,
    stallTimeoutMs: 4000,
    signal,
  })) {
    const current: ViewerVideoStats = stats;
    if (current.framesDecoded) break;
  }
  await session.close();

  await using viewer = await api.sessions.video(
    { sessionId: "s1" },
    {
      signal,
      iceTransportPolicy: "relay",
      timeoutMs: 10000,
      onTrack({ receiver }) {
        receiver.jitterBufferTarget = 0;
      },
    },
  );
  await viewer.renegotiate();
  await viewer.renegotiate({ iceRestart: true, timeoutMs: 2000 });
  const stats: RTCStatsReport = await viewer.getStats();
  const track: MediaStreamTrack = viewer.track;
  const receiver: RTCRtpReceiver = viewer.receiver;
  const state: RTCPeerConnectionState = viewer.state;
  const { closeCode, reason } = await viewer.closed;
  await using audio = await api.cameras.listen({ signal });
  // @ts-expect-error This session receives offers from the server.
  await audio.renegotiate();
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
const unavailable: "video_unavailable" = problemCodes.videoUnavailable;
// @ts-expect-error A raw number is not a CameraId.
void api.cameras.watch({ cameraId: 42, quality: "hd" });
// @ts-expect-error Quality is required.
void api.cameras.watch({ cameraId: CameraId.parse(42) });
// @ts-expect-error Only the declared qualities are accepted.
void api.cameras.watch({ cameraId: CameraId.parse(42), quality: "high" });
// @ts-expect-error Transport options are separate from path parameters.
void api.sessions.video({ sessionId: "s1", signal: AbortSignal.abort() });

async function publish(audio: MediaStreamTrack, video: MediaStreamTrack) {
  const localTracks = { audio, video };
  const upload = await api.cameras.upload({
    localTracks: { video },
  });
  const sender: RTCRtpSender | undefined = upload.senders[0];
  await sender?.replaceTrack(video);
  // @ts-expect-error Uploads have no remote viewer track.
  upload.track;
  // @ts-expect-error This browser offerer allows only the initial negotiation.
  await upload.renegotiate();
  const base: WebRtcSession = upload;
  await base.close();
  await using duplex = await api.cameras.talk({ localTracks });
  await duplex.renegotiate({ iceRestart: true });
  const remote: MediaStreamTrack = duplex.track;
  await using optional = await api.cameras.watch(
    { cameraId: CameraId.parse(1), quality: "sd" },
    { localTracks: { video } },
  );
  // @ts-expect-error This upload needs a video track.
  void api.cameras.upload();
  // @ts-expect-error Audio is required for talk.
  void api.cameras.talk({ localTracks: { video } });
  // @ts-expect-error Radio only receives audio.
  void api.cameras.listen({ localTracks: { audio } });
  // @ts-expect-error The upload cannot send audio.
  void api.cameras.upload({ localTracks: { audio, video } });
  return remote;
}
