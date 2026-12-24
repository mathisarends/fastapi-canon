import assert from "node:assert/strict";
import { ClientError, createClient, ViewerError } from "./dist/index.js";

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
  { session_id: "room ?#" },
  { signal: first.signal },
);
const camera = api.cameras.watch({
  camera_id: 42,
  quality: "hd",
  tag: ["a&b", "c"],
});
const audio = api.cameras.listen({ timeoutMs: 15 });
first.abort();
await assert.rejects(video, { name: "AbortError" });
await assert.rejects(audio, { name: "TimeoutError" });
await assert.rejects(api.sessions.video({ session_id: ".." }), TypeError);
await api.close();
await assert.rejects(camera, { name: "AbortError" });
assert.deepEqual(paths, [
  "wss://example.test/gateway/api/v1/sessions/room%20%3F%23/video",
  "wss://example.test/gateway/api/v1/cameras/42?quality=hd&tag=a%26b&tag=c",
  "wss://example.test/gateway/api/v1/radio",
]);

const opened = [];
const peers = [];
globalThis.WebSocket = class {
  sent = [];
  closes = 0;
  constructor(url) {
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
  addTransceiver(kind, options) {
    this.transceiver = { kind, ...options };
  }
  async setLocalDescription() {
    this.localDescription = {
      type: this.remoteDescription ? "answer" : "offer",
      sdp: "local",
    };
  }
  async setRemoteDescription(description) {
    this.remoteDescription = description;
    this.ontrack({
      track: {
        kind: "video",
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
      ? client.sessions.video({ session_id: "one" }, options)
      : client.cameras.watch({ camera_id: 1, quality: "sd" }, options);
  await tick();
  const socket = opened.at(-1);
  assert.equal(socket.url.searchParams.get("ticket"), "viewer");
  socket.emit({
    type: "session",
    iceServers,
    offerer,
    video: "sendrecv",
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
  const extra = { kind: "audio", stop() {} };
  const receiver = {};
  peer.ontrack({ track: extra, receiver, streams: [] });
  assert.deepEqual(session.tracks, [session.track, extra]);
  assert.deepEqual(session.receivers, [session.receiver, receiver]);
  assert.equal(session.stream.getTracks()[0], session.track);
  assert.equal((await session.getStats()).get("video").framesDecoded, 7);
  const local = offerer === "browser";
  if (local) controller.abort();
  else socket.onclose({ code: 1011, reason: "upstream" });
  assert.deepEqual(
    await session.closed,
    local
      ? { code: 1000, reason: "aborted" }
      : { code: 1011, reason: "upstream" },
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
  assert.ok(error instanceof ViewerError && error instanceof ClientError);
  assert.equal(error.name, "ViewerError");
  assert.equal(error.code, 1008);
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
await client.close();

const conflict = createClient({
  baseUrl: "https://example.test",
  auth: { getCredentials: () => ({ query: { quality: "sd" } }) },
});
await assert.rejects(
  conflict.cameras.watch({ camera_id: 1, quality: "hd" }),
  /conflicts with query input quality/,
);
await conflict.close();
