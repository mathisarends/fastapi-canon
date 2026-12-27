import assert from "node:assert/strict";
import { ApiError, createClient, WebRtcError } from "./dist/index.js";

const paths = [];
const api = createClient({
  baseUrl: "https://example.test/gateway/",
  auth: {
    getCredentials({ transport, url }) {
      assert.equal(transport, "webrtc");
      paths.push(url.href);
      return new Promise(() => {});
    },
  },
});
const first = new AbortController();
const video = api.sessions.video(
  { sessionId: "room ?#" },
  { signal: first.signal },
);
const camera = api.cameras.watch({
  cameraId: 42,
  quality: "hd",
  tag: ["a&b", "c"],
});
const audio = api.cameras.listen({ timeoutMs: 15 });
first.abort();
await assert.rejects(video, { name: "AbortError" });
await assert.rejects(audio, { name: "TimeoutError" });
await assert.rejects(api.sessions.video({ sessionId: ".." }), TypeError);
await api.close();
await assert.rejects(camera, { name: "AbortError" });
assert.deepEqual(paths, [
  "wss://example.test/gateway/api/v1/sessions/room%20%3F%23/video",
  "wss://example.test/gateway/api/v1/cameras/42?quality=hd&tag=a%26b&tag=c",
  "wss://example.test/gateway/api/v1/radio",
]);

const live = createClient({ baseUrl: process.argv[2] });
globalThis.MediaStream = class {
  getTracks() {
    return [];
  }
};
await assert.rejects(live.sessions.video({ sessionId: "busy" }), {
  name: "WebRtcError",
  code: "video_unavailable",
  status: 503,
  closeCode: 1013,
});
await live.close();

const opened = [];
const peers = [];
globalThis.WebSocket = class {
  sent = [];
  closes = 0;
  constructor(url, protocol) {
    assert.equal(protocol, "canon.webrtc.v1");
    this.url = url;
    opened.push(this);
  }
  emit(message) {
    this.onmessage({ data: JSON.stringify(message) });
  }
  send(data) {
    this.sent.push(JSON.parse(data));
  }
  close() {
    this.closes++;
  }
};
globalThis.MediaStream = class {
  tracks = [];
  getTracks() {
    return this.tracks;
  }
  addTrack(track) {
    this.tracks.push(track);
  }
};
globalThis.RTCPeerConnection = class {
  closes = 0;
  candidates = [];
  constructor(config) {
    this.config = config;
    peers.push(this);
  }
  transceivers = [];
  addTransceiver(track, options) {
    this.transceiver = { kind: track.kind ?? track, ...options };
    const sender = { track: typeof track === "string" ? null : track };
    const entry = { ...options, currentDirection: options.direction, sender };
    this.transceivers.push(entry);
    return entry;
  }
  addTrack(track) {
    return this.addTransceiver(track, { direction: "sendrecv" }).sender;
  }
  getTransceivers() {
    return this.transceivers;
  }
  async createOffer({ iceRestart } = {}) {
    return { type: "offer", sdp: iceRestart ? "restart" : "local" };
  }
  async setLocalDescription(description) {
    this.localDescription = description ?? {
      type: this.remoteDescription ? "answer" : "offer",
      sdp: "local",
    };
    if (this.earlyIce) this.onicecandidate({ candidate: null });
  }
  async setRemoteDescription(description) {
    const first = !this.remoteDescription;
    this.remoteDescription = description;
    if (!first) return;
    if (this.kind === null) return;
    this.ontrack({
      track: {
        kind: this.kind ?? "video",
        stop() {
          this.stopped = true;
        },
      },
      receiver: {},
      streams: [],
    });
  }
  async addIceCandidate(candidate) {
    if (candidate?.candidate === "stale")
      throw new DOMException("unusable candidate", "OperationError");
    if (candidate?.candidate === "early")
      throw new DOMException("missing description", "InvalidStateError");
    this.candidates.push(candidate);
  }
  async getStats() {
    return new Map([["video", { framesDecoded: 7 }]]);
  }
  close() {
    this.closes++;
  }
};

const tick = () => new Promise((resolve) => setImmediate(resolve));

async function checkVideo(session, peer) {
  const report = new Map([
    ["audio", { type: "inbound-rtp", kind: "audio" }],
    ["codec", { mimeType: "video/H264" }],
    ["transport", { selectedCandidatePairId: "pair" }],
    ["other", { type: "candidate-pair", nominated: true }],
    [
      "pair",
      {
        localCandidateId: "local",
        remoteCandidateId: "remote",
        currentRoundTripTime: 0.02,
      },
    ],
    ["local", { candidateType: "host" }],
    ["remote", { candidateType: "relay" }],
  ]);
  peer.getStats = async (track) => {
    assert.equal(track, session.track);
    return report;
  };
  assert.equal(await session.videoStats(), undefined);
  const firstFrame = session.waitForFirstFrame({ timeoutMs: 2000 });
  await tick();
  const inbound = {
    id: "stream",
    type: "inbound-rtp",
    kind: "video",
    codecId: "codec",
    transportId: "transport",
    framesDecoded: 0,
    timestamp: 1000,
    bytesReceived: 0,
    jitterBufferDelay: 0,
    jitterBufferEmittedCount: 0,
    totalDecodeTime: 0,
  };
  report.set("stream", inbound);
  const initial = await session.videoStats();
  assert.equal(initial.megabitsPerSecond, undefined);
  assert.equal(initial.decodeMs, undefined);
  await assert.rejects(session.waitForFirstFrame({ timeoutMs: 10 }), {
    name: "TimeoutError",
  });
  await assert.rejects(session.waitForFirstFrame({ timeoutMs: 0 }), RangeError);
  const cancel = new AbortController();
  const wait = session.waitForFirstFrame({ signal: cancel.signal });
  cancel.abort();
  await assert.rejects(wait, { name: "AbortError" });
  report.set("stream", {
    ...inbound,
    framesDecoded: 20,
    timestamp: 2000,
    bytesReceived: 500_000,
    framesPerSecond: 20,
    frameWidth: 1600,
    frameHeight: 900,
    jitterBufferDelay: 0.5,
    jitterBufferEmittedCount: 20,
    totalDecodeTime: 0.04,
  });
  await firstFrame;
  assert.deepEqual(await session.videoStats(), {
    framesDecoded: 20,
    framesPerSecond: 20,
    width: 1600,
    height: 900,
    codec: "H264",
    relayed: true,
    roundTripMs: 20,
    megabitsPerSecond: 4,
    bufferMs: 25,
    decodeMs: 2,
  });
  report.set("remote", { candidateType: "host" });
  const same = await session.videoStats();
  assert.equal(same.relayed, false);
  assert.equal(same.decodeMs, undefined);
  assert.equal(same.megabitsPerSecond, undefined);
  report.set("stream", {
    ...inbound,
    id: "replacement",
    timestamp: 3000,
    bytesReceived: 600_000,
  });
  assert.equal((await session.videoStats()).megabitsPerSecond, undefined);
  assert.equal(session.state, "connected");
}

async function checkWatch(session, peer) {
  for (const options of [
    { intervalMs: 0 },
    { stallTimeoutMs: Infinity },
    { intervalMs: 2 ** 31 },
  ])
    await assert.rejects(
      async () => session.watchVideo(options).next(),
      RangeError,
    );

  let reads = 0;
  let framesDecoded = 3;
  peer.getStats = async (track) => {
    assert.equal(track, session.track);
    reads++;
    const video = {
      type: "inbound-rtp",
      id: "watch",
      kind: "video",
      framesDecoded,
      bytesReceived: framesDecoded * 500_000,
      timestamp: framesDecoded * 1000,
    };
    return new Map([["stream", video]]);
  };

  const samples = [];
  for await (const sample of session.watchVideo({ intervalMs: 2 })) {
    samples.push(sample);
    if (samples.length === 2) break;
    framesDecoded++;
    assert.equal((await session.videoStats()).megabitsPerSecond, undefined);
  }
  assert.equal(samples[0].framesDecoded, 3);
  assert.equal(samples[0].megabitsPerSecond, undefined);
  assert.equal(samples[1].megabitsPerSecond, 4);
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(reads, 3);

  const still = session.watchVideo({ intervalMs: 5, stallTimeoutMs: 30 });
  await assert.rejects(
    async () => {
      for await (const stats of still) assert.equal(stats.framesDecoded, 4);
    },
    { name: "TimeoutError" },
  );
  assert.equal(session.state, "connected");

  const read = peer.getStats;
  peer.getStats = async (track) => {
    framesDecoded++;
    return read(track);
  };
  const frequent = session.watchVideo({ intervalMs: 200, stallTimeoutMs: 150 });
  const start = (await frequent.next()).value;
  const continued = (await frequent.next()).value;
  assert.ok(continued.framesDecoded > start.framesDecoded);
  assert.equal(continued.megabitsPerSecond, 4);
  await frequent.return();

  const controller = new AbortController();
  const waiting = session.watchVideo({
    intervalMs: 10000,
    signal: controller.signal,
  });
  await waiting.next();
  const pending = waiting.next();
  controller.abort();
  await assert.rejects(pending, { name: "AbortError" });

  peer.getStats = async () => new Map();
  await assert.rejects(
    session.watchVideo({ intervalMs: 5, stallTimeoutMs: 25 }).next(),
    { name: "TimeoutError" },
  );
  peer.getStats = () => new Promise(() => {});
  await assert.rejects(session.watchVideo({ stallTimeoutMs: 25 }).next(), {
    name: "TimeoutError",
  });
  const blocked = session.watchVideo();
  const first = blocked.next();
  await tick();
  await blocked.return();
  assert.equal((await first).done, true);

  const abort = new AbortController();
  const reading = session.watchVideo({ signal: abort.signal }).next();
  const reason = new Error("cancel only the watcher");
  abort.abort(reason);
  await assert.rejects(reading, (error) => error === reason);
  assert.equal(session.state, "connected");
}

let renewals = 0;
const client = createClient({
  baseUrl: "https://example.test",
  auth: {
    getCredentials: () => ({ query: { ticket: renewals ? "new" : "viewer" } }),
    onCredentialsExpired({ transport, url }) {
      assert.equal(transport, "webrtc");
      assert.equal(url.searchParams.has("ticket"), false);
      renewals++;
    },
  },
});
const iceServers = [{ urls: "turn:relay.example.test" }];
for (const offerer of ["browser", "peer"]) {
  const controller = new AbortController();
  const options = { iceTransportPolicy: "relay", signal: controller.signal };
  const pending =
    offerer === "browser"
      ? client.sessions.video({ sessionId: "one" }, options)
      : client.cameras.watch({ cameraId: 1, quality: "sd" }, options);
  await tick();
  const socket = opened.at(-1);
  assert.equal(socket.url.searchParams.get("ticket"), "viewer");
  socket.emit({
    type: "session",
    iceServers,
    offerer,
    renegotiation: true,
    video: offerer === "browser" ? "sendonly" : "sendrecv",
    audio: "inactive",
  });
  const remoteType = offerer === "browser" ? "answer" : "offer";
  socket.emit({ type: remoteType, sdp: "remote" });
  socket.emit({ type: "candidate", candidate: "candidate:1" });
  socket.emit({ type: "ice_complete" });
  await tick();
  const peer = peers.at(-1);
  assert.deepEqual(peer.config, { iceServers, iceTransportPolicy: "relay" });
  if (offerer === "browser")
    assert.deepEqual(peer.transceiver, {
      kind: "video",
      direction: "recvonly",
    });
  assert.equal(peer.remoteDescription.type, remoteType);
  assert.deepEqual(
    peer.candidates.map((c) => c?.candidate ?? null),
    ["candidate:1", null],
  );
  peer.onicecandidate({ candidate: null });
  assert.deepEqual(socket.sent, [
    { type: offerer === "browser" ? "offer" : "answer", sdp: "local" },
    { type: "ice_complete" },
  ]);
  peer.connectionState = "connected";
  peer.onconnectionstatechange();
  assert.equal(await Promise.race([pending, tick()]), undefined);
  socket.emit({ type: "state", state: "connected" });
  const session = await pending;
  socket.emit({ type: "candidate", candidate: "stale" });
  await tick();
  assert.equal(session.state, "connected");
  assert.deepEqual(session.receivers, [session.receiver]);
  const extra = { kind: "video", stop() {} };
  const receiver = {};
  peer.ontrack({ track: extra, receiver, streams: [] });
  assert.deepEqual(session.tracks, [session.track, extra]);
  assert.deepEqual(session.receivers, [session.receiver, receiver]);
  assert.equal(session.stream.getTracks()[0], session.track);
  assert.equal((await session.getStats()).get("video").framesDecoded, 7);
  const local = offerer === "browser";
  assert.equal(session.offerer, offerer);
  if (local) {
    await assert.rejects(session.renegotiate({ timeoutMs: 0 }), RangeError);
    const updated = session.renegotiate();
    await assert.rejects(session.renegotiate(), { name: "InvalidStateError" });
    await tick();
    assert.deepEqual(socket.sent.at(-1), { type: "offer", sdp: "local" });
    socket.emit({ type: "answer", sdp: "updated" });
    await updated;
    assert.equal(peer.remoteDescription.sdp, "updated");
    peer.earlyIce = true;
    const restart = session.renegotiate({ iceRestart: true });
    await tick();
    assert.deepEqual(socket.sent.slice(-2), [
      { type: "offer", sdp: "restart" },
      { type: "ice_complete" },
    ]);
    socket.emit({ type: "answer", sdp: "restarted" });
    await restart;
    assert.equal(peer.remoteDescription.sdp, "restarted");
  } else {
    assert.equal(session.renegotiate, undefined);
    socket.emit({ type: "offer", sdp: "second" });
    await tick();
    assert.equal(peer.remoteDescription.sdp, "second");
    assert.deepEqual(socket.sent.at(-1), { type: "answer", sdp: "local" });
  }
  assert.equal(session.state, "connected");
  if (local) {
    await checkVideo(session, peer);
    await checkWatch(session, peer);
  }
  peer.getStats = () => new Promise(() => {});
  const waiting = session.waitForFirstFrame();
  const watching = session.watchVideo().next();
  if (local) controller.abort();
  else socket.onclose({ code: 1011, reason: "upstream" });
  await assert.rejects(waiting, {
    name: "WebRtcError",
    ...(await session.closed),
  });
  if (local) assert.equal((await watching).done, true);
  else await assert.rejects(watching, { name: "WebRtcError", closeCode: 1011 });
  await assert.rejects(session.waitForFirstFrame(), WebRtcError);
  assert.deepEqual(
    await session.closed,
    local
      ? { closeCode: 1000, reason: "aborted" }
      : { closeCode: 1011, reason: "upstream" },
  );
  await session.close();
  assert.equal(session.track.stopped, true);
  assert.equal(session.state, "closed");
  assert.equal(socket.closes, 1);
  assert.equal(peer.closes, 1);
}
assert.equal(renewals, 0);
const expired = client.cameras.listen();
await tick();
opened.at(-1).onclose({ code: 1008, reason: "credentials_expired" });
await assert.rejects(expired, (error) => {
  assert.ok(error instanceof WebRtcError && error instanceof ApiError);
  assert.equal(error.name, "WebRtcError");
  assert.equal(error.code, "credentials_expired");
  assert.equal(error.closeCode, 1008);
  assert.equal(error.reason, "credentials_expired");
  return true;
});
const retry = client.cameras.listen();
await tick();
assert.equal(renewals, 1);
assert.equal(opened.length, 4);
const last = opened.at(-1);
assert.equal(last.url.searchParams.get("ticket"), "new");
last.emit({
  type: "session",
  offerer: "peer",
  audio: "sendonly",
  video: "inactive",
  iceServers,
});
last.emit({ type: "candidate", candidate: "early" });
await assert.rejects(retry, { name: "InvalidStateError" });
assert.equal(last.closes, 1);
const radio = client.cameras.listen();
await tick();
const radioSocket = opened.at(-1);
radioSocket.emit({
  type: "session",
  offerer: "peer",
  audio: "sendonly",
  video: "inactive",
  iceServers,
});
await tick();
const radioPeer = peers.at(-1);
radioPeer.kind = "audio";
radioPeer.connectionState = "connected";
radioSocket.emit({ type: "offer", sdp: "radio" });
radioSocket.emit({ type: "state", state: "connected" });
const listener = await radio;
assert.equal(await listener.videoStats(), undefined);
await assert.rejects(listener.waitForFirstFrame(), {
  name: "NotSupportedError",
});
await assert.rejects(listener.watchVideo().next(), {
  name: "NotSupportedError",
});
const videoTrack = {
  kind: "video",
  readyState: "live",
  stop() {
    this.stopped = true;
  },
};
const microphone = {
  kind: "audio",
  readyState: "live",
  stop() {
    this.stopped = true;
  },
};
const beforeInvalid = opened.length;
await assert.rejects(client.cameras.upload(), TypeError);
await assert.rejects(
  client.cameras.upload({ localTracks: { video: microphone } }),
  TypeError,
);
await assert.rejects(
  client.cameras.listen({ localTracks: { audio: microphone } }),
  TypeError,
);
await assert.rejects(
  client.cameras.upload({
    localTracks: { video: { ...videoTrack, readyState: "ended" } },
  }),
  TypeError,
);
assert.equal(opened.length, beforeInvalid);

for (const mode of ["upload", "talk", "watch"]) {
  const localTracks = { video: videoTrack };
  if (mode === "talk") localTracks.audio = microphone;
  const opening =
    mode === "watch"
      ? client.cameras.watch({ cameraId: 7, quality: "hd" }, { localTracks })
      : client.cameras[mode]({ localTracks });
  await tick();
  const socket = opened.at(-1);
  socket.emit({
    type: "session",
    iceServers,
    offerer: mode === "watch" ? "peer" : "browser",
    renegotiation: mode !== "upload",
    video: mode === "upload" ? "recvonly" : "sendrecv",
    audio: mode === "talk" ? "recvonly" : "inactive",
  });
  await tick();
  const pc = peers.at(-1);
  if (mode === "upload") pc.kind = null;
  pc.connectionState = "connected";
  socket.emit({ type: mode === "watch" ? "offer" : "answer", sdp: "test" });
  socket.emit({ type: "state", state: "connected" });
  const session = await opening;
  assert.deepEqual(
    session.senders.map((sender) => sender.track),
    Object.values(localTracks),
  );
  if (mode === "upload") {
    assert.equal(session.renegotiate, undefined);
    assert.equal("track" in session, false);
    assert.equal("videoStats" in session, false);
    assert.equal(pc.transceiver.direction, "sendonly");
  } else {
    assert.equal(session.track.kind, "video");
    assert.equal(pc.transceivers[0].direction, "sendrecv");
  }
  if (mode === "talk") assert.equal(pc.transceivers[1].direction, "sendonly");
  await session.close();
  assert.equal(videoTrack.stopped, undefined);
  assert.equal(microphone.stopped, undefined);
}

const rejectedUpload = client.cameras.upload({
  localTracks: { video: videoTrack },
});
await tick();
const uploadSocket = opened.at(-1);
uploadSocket.emit({
  type: "session",
  iceServers,
  offerer: "browser",
  audio: "inactive",
  video: "recvonly",
});
await tick();
const deniedPeer = peers.at(-1);
deniedPeer.kind = null;
deniedPeer.transceivers[0].currentDirection = "inactive";
uploadSocket.emit({ type: "answer", sdp: "declined" });
await assert.rejects(rejectedUpload, /did not accept a local track/);
assert.equal(deniedPeer.closes, 1);
assert.equal(videoTrack.stopped, undefined);

const different = client.cameras.upload({ localTracks: { video: videoTrack } });
await tick();
opened.at(-1).emit({
  type: "session",
  iceServers,
  offerer: "browser",
  audio: "inactive",
  video: "sendonly",
});
await assert.rejects(different, /contract/);
const missing = client.sessions.video({ sessionId: "stale" });
await tick();
opened.at(-1).emit({
  type: "session",
  iceServers,
  offerer: "browser",
  video: "sendonly",
  audio: "inactive",
});
await assert.rejects(missing, /contract/);
async function connectedViewer() {
  const opening = client.sessions.video({ sessionId: "renegotiation" });
  await tick();
  const socket = opened.at(-1);
  socket.emit({
    type: "session",
    iceServers,
    offerer: "browser",
    renegotiation: true,
    video: "sendonly",
    audio: "inactive",
  });
  await tick();
  const peer = peers.at(-1);
  peer.connectionState = "connected";
  socket.emit({ type: "answer", sdp: "remote" });
  socket.emit({ type: "state", state: "connected" });
  return { session: await opening, peer, socket };
}
const slow = await connectedViewer();
await assert.rejects(slow.session.renegotiate({ timeoutMs: 20 }), {
  name: "WebRtcError",
  closeCode: 1013,
  code: "connection_timeout",
});
assert.deepEqual(await slow.session.closed, {
  closeCode: 1013,
  reason: "connection_timeout",
});
assert.equal(slow.peer.closes, 1);
const interrupted = await connectedViewer();
const restarting = interrupted.session.renegotiate({ iceRestart: true });
await tick();
interrupted.socket.onclose({ code: 1001, reason: "worker_shutdown" });
await assert.rejects(restarting, {
  name: "WebRtcError",
  closeCode: 1001,
  reason: "worker_shutdown",
});
await assert.rejects(interrupted.session.renegotiate(), WebRtcError);
const duplicate = await connectedViewer();
duplicate.socket.emit({ type: "answer", sdp: "unexpected" });
assert.equal((await duplicate.session.closed).closeCode, 1011);

const refused = client.sessions.video({ sessionId: "busy" });
await tick();
opened.at(-1).onclose({ code: 1013, reason: "video_unavailable" });
await assert.rejects(refused, {
  name: "WebRtcError",
  code: "video_unavailable",
  status: 503,
  closeCode: 1013,
});
const mismatched = client.sessions.video({ sessionId: "busy" });
await tick();
opened.at(-1).onclose({ code: 1011, reason: "video_unavailable" });
await assert.rejects(mismatched, { name: "WebRtcError", status: undefined });
const unrelated = client.cameras.listen();
await tick();
opened.at(-1).onclose({ code: 1013, reason: "video_unavailable" });
await assert.rejects(unrelated, { name: "WebRtcError", status: undefined });
await client.close();

const conflict = createClient({
  baseUrl: "https://example.test",
  auth: { getCredentials: () => ({ query: { quality: "sd" } }) },
});
await assert.rejects(
  conflict.cameras.watch({ cameraId: 1, quality: "hd" }),
  /conflicts with query input quality/,
);
await conflict.close();
