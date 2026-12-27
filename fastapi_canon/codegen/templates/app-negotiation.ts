export type Description = { type: "offer" | "answer"; sdp: string };

export class Negotiation {
  private waiting = false;
  private buffered: unknown[] | undefined;

  constructor(
    private readonly peer: RTCPeerConnection,
    private readonly offerer: "browser" | "peer",
    private readonly send: (message: unknown) => void,
  ) {}

  async offer(iceRestart = false) {
    if (this.offerer !== "browser" || this.waiting)
      throw new DOMException("Cannot send another offer", "InvalidStateError");
    this.waiting = true;
    const offer = await this.peer.createOffer({ iceRestart });
    await this.local(offer);
  }

  async receive(description: Description) {
    if (description.type === "offer" ? this.offerer !== "peer" : !this.waiting)
      throw new TypeError("Unexpected WebRTC description");
    await this.peer.setRemoteDescription(description);
    if (description.type === "offer") await this.local();
    else this.waiting = false;
  }

  candidate(candidate: RTCIceCandidate | null) {
    if (candidate?.candidate === "") return;
    const message = candidate
      ? { type: "candidate", ...candidate.toJSON() }
      : { type: "ice_complete" };
    if (this.buffered) this.buffered.push(message);
    else this.send(message);
  }

  private async local(description?: RTCSessionDescriptionInit) {
    // Send SDP before any ICE events queued while applying it.
    this.buffered = [];
    await this.peer.setLocalDescription(description);
    this.send(this.peer.localDescription);
    for (const candidate of this.buffered) this.send(candidate);
    this.buffered = undefined;
  }
}
