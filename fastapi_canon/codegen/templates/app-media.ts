const kinds = ["video", "audio"] as const;
type Kind = (typeof kinds)[number];
type Tracks<K extends Kind> = Readonly<Partial<Record<K, MediaStreamTrack>>>;

export interface MediaDescription {
  readonly offerer: "browser" | "peer";
  readonly audio: RTCRtpTransceiverDirection;
  readonly video: RTCRtpTransceiverDirection;
}

export interface ViewerOptions {
  readonly signal?: AbortSignal;
  /** Total setup time. Defaults to the server budget plus one second for transport. */
  readonly timeoutMs?: number;
  readonly iceTransportPolicy?: RTCIceTransportPolicy;
  readonly onTrack?: (event: RTCTrackEvent) => void;
}

/** Pass live tracks from the caller. Closing the session leaves them running. */
export type MediaOptions<
  Send extends Kind = Kind,
  Required extends Send = never,
> = ViewerOptions &
  ([Required] extends [never]
    ? { readonly localTracks?: Tracks<Send> }
    : {
        readonly localTracks: Tracks<Send> &
          Readonly<Record<Required, MediaStreamTrack>>;
      });

export class SessionMedia {
  readonly senders: RTCRtpSender[] = [];
  readonly incoming: Kind[] = [];
  private readonly tracks: Tracks<Kind>;

  constructor(
    private readonly media: MediaDescription,
    tracks: Tracks<Kind> = {},
  ) {
    this.tracks = { ...tracks };
    for (const kind of kinds) {
      const direction = media[kind];
      if (direction === "sendonly" || direction === "sendrecv")
        this.incoming.push(kind);
      const track = this.tracks[kind];
      if (direction === "recvonly" && !track)
        throw new TypeError("Missing local " + kind + " track");
      if (track && direction !== "recvonly" && direction !== "sendrecv")
        throw new TypeError("The session cannot send local " + kind);
      if (track && (track.kind !== kind || track.readyState !== "live"))
        throw new TypeError("Expected a live " + kind + " track");
    }
  }

  attach(peer: RTCPeerConnection) {
    for (const kind of kinds) {
      const track = this.tracks[kind];
      const receive = this.incoming.includes(kind);
      if (this.media.offerer === "peer") {
        // addTrack lets an incoming offer reuse the sender's transceiver.
        if (track) this.senders.push(peer.addTrack(track));
      } else if (track || receive) {
        const direction = !track
          ? "recvonly"
          : receive
            ? "sendrecv"
            : "sendonly";
        const transceiver = peer.addTransceiver(track ?? kind, { direction });
        if (track) this.senders.push(transceiver.sender);
      }
    }
  }

  verifySending(peer: RTCPeerConnection) {
    for (const sender of this.senders) {
      const transceiver = peer
        .getTransceivers()
        .find((t) => t.sender === sender);
      const direction = transceiver?.currentDirection;
      if (direction !== "sendonly" && direction !== "sendrecv")
        throw new TypeError("The peer did not accept a local track");
    }
  }
}
