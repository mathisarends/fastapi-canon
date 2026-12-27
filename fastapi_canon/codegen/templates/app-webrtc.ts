import type { sessionAuth } from "./auth.js";
import { queryString, type HttpPath } from "./url.js";
import { ApiError, closeErrorCode } from "./problem.js";
import { checkTimeout, videoReceiver, type VideoReceiver } from "./video.js";

export type { ViewerVideoStats } from "./video.js";

export interface ViewerRequest {
  readonly path: HttpPath;
  readonly query?: Record<string, unknown>;
  readonly timeoutMs: number;
  readonly subprotocol?: string;
  readonly errors?: readonly {
    code: string;
    closeCode: number;
    status: number;
  }[];
}

export interface ViewerOptions {
  readonly signal?: AbortSignal;
  /** Total setup time. Defaults to the server budget plus one second for transport. */
  readonly timeoutMs?: number;
  readonly iceTransportPolicy?: RTCIceTransportPolicy;
  readonly onTrack?: (event: RTCTrackEvent) => void;
}

export interface ViewerClose {
  readonly closeCode: number;
  readonly reason: string;
  readonly status?: number | undefined;
}

export class WebRtcError extends ApiError implements ViewerClose {
  constructor(
    readonly closeCode: number,
    readonly reason: string,
    status?: number,
  ) {
    super(`WebRTC session closed (${closeCode}): ${reason}`, {
      code: closeErrorCode(reason, "webrtc_error"),
      status,
    });
    this.name = "WebRtcError";
  }
}

export interface ViewerSession extends AsyncDisposable, VideoReceiver {
  readonly stream: MediaStream;
  readonly tracks: readonly MediaStreamTrack[];
  readonly receivers: readonly RTCRtpReceiver[];
  readonly track: MediaStreamTrack;
  readonly streams: readonly MediaStream[];
  readonly receiver: RTCRtpReceiver;
  readonly state: RTCPeerConnectionState;
  readonly closed: Promise<ViewerClose>;
  getStats(): Promise<RTCStatsReport>;
  close(): Promise<void>;
}

type Greeting = {
  type: "session";
  offerer: "browser" | "peer";
  audio: RTCRtpTransceiverDirection;
  video: RTCRtpTransceiverDirection;
  iceServers: RTCIceServer[];
};

type Message =
  | Greeting
  | { type: "offer" | "answer"; sdp: string }
  | ({ type: "candidate" } & RTCIceCandidateInit)
  | { type: "ice_complete" }
  | { type: "state"; state: RTCPeerConnectionState };

export function viewers(
  baseUrl: string,
  auth: ReturnType<typeof sessionAuth>,
  lifetime: AbortSignal,
) {
  return async (
    request: ViewerRequest,
    options: ViewerOptions = {},
  ): Promise<ViewerSession> => {
    auth.checkCaller(options.signal);
    const { path, query } = request;
    const timeoutMs = options.timeoutMs ?? request.timeoutMs + 1_000;
    checkTimeout(timeoutMs);
    const url = new URL(baseUrl);
    const suffix = typeof path === "string" ? path : path();
    if (suffix.split("/").some((part) => /^(?:\.|%2e){1,2}$/i.test(part)))
      throw new TypeError("Dot segments are invalid in WebRTC paths");
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    url.pathname = url.pathname.replace(/\/+$/, "") + suffix;
    url.search = queryString(query ?? {});
    const deadline = new AbortController();
    const timer = setTimeout(
      () =>
        deadline.abort(
          new DOMException("WebRTC setup timed out", "TimeoutError"),
        ),
      timeoutMs,
    );
    const signal = AbortSignal.any([
      lifetime,
      deadline.signal,
      ...(options.signal ? [options.signal] : []),
    ]);
    try {
      const context = {
        transport: "webrtc" as const,
        url: new URL(url),
        signal,
      };
      const { value, version } = await auth.credentials(context);
      signal.throwIfAborted();
      for (const [name, entry] of Object.entries(value.query ?? {})) {
        if (url.searchParams.has(name))
          throw new TypeError(`Credential conflicts with query input ${name}`);
        url.searchParams.set(name, entry);
      }
      return await negotiate(url, signal, request, options, timeoutMs, () =>
        auth.renew(context, version),
      );
    } finally {
      clearTimeout(timer);
    }
  };
}

function negotiate(
  url: URL,
  signal: AbortSignal,
  request: ViewerRequest,
  options: ViewerOptions,
  timeoutMs: number,
  renew: () => Promise<boolean>,
): Promise<ViewerSession> {
  return new Promise((resolve, reject) => {
    const stream = new MediaStream();
    const receivers = new Set<RTCRtpReceiver>();
    const lifetime = new AbortController();
    const socket = new WebSocket(url, request.subprotocol);
    let pc: RTCPeerConnection | undefined;
    let primary: RTCTrackEvent | undefined;
    let primaryKind: "audio" | "video";
    let remoteConnected = false;
    let ready = false;
    let ended = false;
    let finish!: (result: ViewerClose) => void;
    const closed = new Promise<ViewerClose>((resolve) => {
      finish = resolve;
    });

    function end(code: number, reason: string, error?: unknown) {
      if (ended) return;
      ended = true;
      signal.removeEventListener("abort", abort);
      socket.onmessage = socket.onerror = socket.onclose = null;
      socket.close();
      pc?.close();
      for (const track of stream.getTracks()) track.stop();
      const status = request.errors?.find(
        (item) => item.closeCode === code && item.code === reason,
      )?.status;
      finish({ closeCode: code, reason, ...(status ? { status } : {}) });
      if (ready) lifetime.abort(new WebRtcError(code, reason, status));
      else reject(error ?? new WebRtcError(code, reason, status));
    }

    function abort() {
      end(1000, "aborted", signal.reason);
    }

    async function close() {
      end(1000, "closed");
    }

    function connected() {
      if (
        ended ||
        ready ||
        !primary ||
        !remoteConnected ||
        pc?.connectionState !== "connected"
      )
        return;
      ready = true;
      const peer = pc;
      resolve({
        ...videoReceiver(peer, primary.track, lifetime.signal, timeoutMs),
        stream,
        get tracks() {
          return stream.getTracks();
        },
        get receivers() {
          return [...receivers];
        },
        track: primary.track,
        streams: primary.streams,
        receiver: primary.receiver,
        get state() {
          return ended ? "closed" : peer.connectionState;
        },
        getStats: () => peer.getStats(),
        closed,
        close,
        [Symbol.asyncDispose]: close,
      });
    }

    function fail(error: unknown) {
      end(1011, "viewer_failure", error);
    }

    function send(message: unknown) {
      if (!ended) socket.send(JSON.stringify(message));
    }

    async function start(hello: Greeting) {
      if (
        pc ||
        !["browser", "peer"].includes(hello.offerer) ||
        !Array.isArray(hello.iceServers)
      )
        throw new TypeError("Invalid WebRTC greeting");
      const kinds = (["video", "audio"] as const).filter(
        (kind) => hello[kind] === "sendonly" || hello[kind] === "sendrecv",
      );
      const [first] = kinds;
      if (!first) throw new TypeError("Peer has no outgoing media");
      primaryKind = first;
      const peer = new RTCPeerConnection({
        iceServers: hello.iceServers,
        iceTransportPolicy: options.iceTransportPolicy ?? "all",
      });
      pc = peer;
      peer.ontrack = (event) => {
        if (ended) return;
        try {
          stream.addTrack(event.track);
          receivers.add(event.receiver);
          if (event.track.kind === primaryKind) primary ??= event;
          options.onTrack?.(event);
          connected();
        } catch (error) {
          fail(error);
        }
      };
      peer.onconnectionstatechange = () => {
        if (
          peer.connectionState === "failed" ||
          peer.connectionState === "closed"
        )
          end(1011, "connection_failed");
        else connected();
      };
      peer.onicecandidate = ({ candidate }) => {
        if (ended || candidate?.candidate === "") return;
        try {
          send(
            candidate
              ? { type: "candidate", ...candidate.toJSON() }
              : { type: "ice_complete" },
          );
        } catch (error) {
          fail(error);
        }
      };
      if (hello.offerer === "browser") {
        for (const kind of kinds)
          peer.addTransceiver(kind, { direction: "recvonly" });
        await peer.setLocalDescription();
        send(peer.localDescription);
      }
    }

    async function receive(data: unknown) {
      if (ended) return;
      if (typeof data !== "string") throw new TypeError("Expected WebRTC text");
      const message: Message = JSON.parse(data);
      if (message.type === "session") return start(message);
      if (!pc) throw new TypeError("Expected WebRTC greeting");
      switch (message.type) {
        case "offer":
        case "answer":
          if (pc.remoteDescription)
            throw new TypeError("Unexpected second description");
          await pc.setRemoteDescription(message);
          if (!ended && message.type === "offer") {
            await pc.setLocalDescription();
            send(pc.localDescription);
          }
          break;
        case "candidate":
          try {
            await pc.addIceCandidate(message);
          } catch (error) {
            if (!(
              error instanceof DOMException && error.name === "OperationError"
            ))
              throw error;
          }
          break;
        case "ice_complete":
          await pc.addIceCandidate(null);
          break;
        case "state":
          remoteConnected = message.state === "connected";
          if (message.state === "failed") end(1011, "connection_failed");
          else if (message.state === "closed") end(1000, "peer_closed");
          else connected();
          break;
        default:
          throw new TypeError("Unexpected WebRTC message");
      }
    }

    let pending = Promise.resolve();
    socket.onmessage = (event) => {
      pending = pending.then(() => receive(event.data)).catch(fail);
    };
    socket.onclose = (event) => {
      if (event.code === 1008 && event.reason === "credentials_expired")
        void renew().catch(() => {});
      end(event.code, event.reason);
    };
    socket.onerror = () => end(1006, "signaling_failed");
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) abort();
  });
}
