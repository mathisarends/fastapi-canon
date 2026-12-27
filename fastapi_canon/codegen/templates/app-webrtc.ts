import type { sessionAuth } from "./auth.ts";
import { queryString, type HttpPath } from "./url.ts";
import { ApiError, closeErrorCode } from "./problem.ts";
import {
  SessionMedia,
  type MediaDescription,
  type MediaOptions,
} from "./media.ts";
import { Negotiation, type Description } from "./negotiation.ts";
import { checkTimeout, videoReceiver, type VideoReceiver } from "./video.ts";

export type { MediaOptions, ViewerOptions } from "./media.ts";
export type { ViewerVideoStats } from "./video.ts";

type Offerer = MediaDescription["offerer"];

export interface ViewerRequest<
  O extends Offerer = Offerer,
  R extends boolean = boolean,
> extends MediaDescription {
  readonly offerer: O;
  readonly renegotiation: R;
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

interface NegotiationOptions {
  readonly iceRestart?: boolean;
  readonly timeoutMs?: number;
}

export interface WebRtcSession<
  O extends Offerer = Offerer,
  R extends boolean = boolean,
> extends AsyncDisposable {
  readonly offerer: O;
  /** Resolves once the new remote answer has been applied. */
  readonly renegotiate: O extends "browser"
    ? R extends true
      ? (options?: NegotiationOptions) => Promise<void>
      : undefined
    : undefined;
  readonly senders: readonly RTCRtpSender[];
  readonly state: RTCPeerConnectionState;
  readonly closed: Promise<ViewerClose>;
  getStats(): Promise<RTCStatsReport>;
  close(): Promise<void>;
}

export interface ViewerSession<
  O extends Offerer = Offerer,
  R extends boolean = boolean,
>
  extends WebRtcSession<O, R>, VideoReceiver {
  readonly stream: MediaStream;
  readonly tracks: readonly MediaStreamTrack[];
  readonly receivers: readonly RTCRtpReceiver[];
  readonly track: MediaStreamTrack;
  readonly streams: readonly MediaStream[];
  readonly receiver: RTCRtpReceiver;
}

interface Greeting extends MediaDescription {
  type: "session";
  renegotiation?: boolean;
  iceServers: RTCIceServer[];
}

type Message =
  | Greeting
  | Description
  | ({ type: "candidate" } & RTCIceCandidateInit)
  | { type: "ice_complete" }
  | { type: "state"; state: RTCPeerConnectionState };

export function viewers(
  baseUrl: string,
  auth: ReturnType<typeof sessionAuth>,
  lifetime: AbortSignal,
) {
  function open<O extends Offerer, R extends boolean>(
    request: ViewerRequest<O, R>,
    options?: MediaOptions,
  ): Promise<WebRtcSession<O, R> | ViewerSession<O, R>>;
  async function open(
    request: ViewerRequest,
    options: MediaOptions = {},
  ): Promise<WebRtcSession | ViewerSession> {
    auth.checkCaller(options.signal);
    const media = new SessionMedia(request, options.localTracks);
    const { path, query } = request;
    const timeoutMs = options.timeoutMs ?? request.timeoutMs + 1_000;
    checkTimeout(timeoutMs);
    const url = new URL(baseUrl);
    const suffix = typeof path === "string" ? path : path();
    if (suffix.split("/").some((part) => /^(?:\.|%2e){1,2}$/i.test(part)))
      throw new TypeError("Dot segments are invalid in WebRTC paths");
    if (url.protocol === "https:") url.protocol = "wss:";
    else if (url.protocol === "http:") url.protocol = "ws:";
    else if (url.protocol !== "ws:" && url.protocol !== "wss:")
      throw new TypeError("Expected an HTTP or WebSocket base URL");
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
      return await negotiate(
        url,
        signal,
        request,
        options,
        media,
        timeoutMs,
        () => auth.renew(context, version),
      );
    } finally {
      clearTimeout(timer);
    }
  }
  return open;
}

function negotiate(
  url: URL,
  signal: AbortSignal,
  request: ViewerRequest,
  options: MediaOptions,
  media: SessionMedia,
  timeoutMs: number,
  renew: () => Promise<boolean>,
): Promise<WebRtcSession | ViewerSession> {
  return new Promise((resolve, reject) => {
    const stream = new MediaStream();
    const receivers = new Set<RTCRtpReceiver>();
    const lifetime = new AbortController();
    const socket = new WebSocket(url, request.subprotocol);
    let pc: RTCPeerConnection | undefined;
    let primary: RTCTrackEvent | undefined;
    const [primaryKind] = media.incoming;
    let negotiation: Negotiation | undefined;
    let round:
      | {
          resolve: () => void;
          reject: (error: unknown) => void;
          timer: ReturnType<typeof setTimeout>;
        }
      | undefined;
    let described = false;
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
      const failure = new WebRtcError(code, reason, status);
      if (round) {
        clearTimeout(round.timer);
        round.reject(error ?? failure);
        round = undefined;
      }
      if (ready) lifetime.abort(failure);
      else reject(error ?? failure);
    }

    function abort() {
      end(1000, "aborted", signal.reason);
    }

    async function close() {
      end(1000, "closed");
    }

    async function renegotiate(
      options: NegotiationOptions = {},
    ): Promise<void> {
      lifetime.signal.throwIfAborted();
      const session = negotiation;
      if (!session || round)
        throw new DOMException("Negotiation in progress", "InvalidStateError");
      const timeout = options.timeoutMs ?? timeoutMs;
      checkTimeout(timeout);
      const restart = options.iceRestart ?? false;
      return new Promise<void>((resolve, reject) => {
        const timer = setTimeout(
          () => end(1013, "connection_timeout"),
          timeout,
        );
        round = { resolve, reject, timer };
        pending = pending
          .then(async () => {
            if (!ended) await session.offer(restart);
          })
          .catch(fail);
      });
    }

    function connected() {
      if (
        ended ||
        ready ||
        !described ||
        (primaryKind && !primary) ||
        !remoteConnected ||
        pc?.connectionState !== "connected"
      )
        return;
      ready = true;
      const peer = pc;
      const session = {
        offerer: request.offerer,
        renegotiate:
          request.renegotiation && request.offerer === "browser"
            ? renegotiate
            : undefined,
        senders: media.senders,
        stream,
        get tracks() {
          return stream.getTracks();
        },
        get receivers() {
          return [...receivers];
        },
        get state() {
          return ended ? "closed" : peer.connectionState;
        },
        getStats: () => peer.getStats(),
        closed,
        close,
        [Symbol.asyncDispose]: close,
      };
      if (!primary) return resolve(session);
      resolve(
        Object.assign(session, {
          ...videoReceiver(peer, primary.track, lifetime.signal, timeoutMs),
          track: primary.track,
          receiver: primary.receiver,
          streams: primary.streams,
        }),
      );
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
      if (
        (request.renegotiation && hello.renegotiation !== true) ||
        hello.offerer !== request.offerer ||
        hello.audio !== request.audio ||
        hello.video !== request.video
      )
        throw new TypeError("WebRTC session differs from its contract");
      const peer = new RTCPeerConnection({
        iceServers: hello.iceServers,
        iceTransportPolicy: options.iceTransportPolicy ?? "all",
      });
      pc = peer;
      peer.ontrack = (event) => {
        if (ended) return;
        try {
          if (!media.incoming.some((kind) => kind === event.track.kind)) {
            event.track.stop();
            throw new TypeError("Unexpected remote media track");
          }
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
      const signaling = new Negotiation(peer, request.offerer, send);
      negotiation = signaling;
      peer.onicecandidate = ({ candidate }) => {
        if (ended) return;
        try {
          signaling.candidate(candidate);
        } catch (error) {
          fail(error);
        }
      };
      media.attach(peer);
      if (hello.offerer === "browser") await signaling.offer();
    }

    async function receive(data: unknown) {
      if (ended) return;
      if (typeof data !== "string") throw new TypeError("Expected WebRTC text");
      const message: Message = JSON.parse(data);
      if (message.type === "session") return start(message);
      if (!pc || !negotiation) throw new TypeError("Expected WebRTC greeting");
      switch (message.type) {
        case "offer":
        case "answer":
          if (described && !request.renegotiation)
            throw new TypeError("Unexpected WebRTC renegotiation");
          await negotiation.receive(message);
          if (!ended) {
            media.verifySending(pc);
            described = true;
            if (round && message.type === "answer") {
              clearTimeout(round.timer);
              round.resolve();
              round = undefined;
            }
            connected();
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
