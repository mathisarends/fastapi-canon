from collections.abc import AsyncIterator
from enum import StrEnum
from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ConnectionState(StrEnum):
    NEW = "new"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    FAILED = "failed"
    CLOSED = "closed"


class _Kind(StrEnum):
    OFFER = "offer"
    ANSWER = "answer"
    CANDIDATE = "candidate"
    ICE_COMPLETE = "ice_complete"


class _Signal(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, populate_by_name=True
    )


class Offer(_Signal):
    type: Literal[_Kind.OFFER] = _Kind.OFFER
    sdp: str = Field(min_length=1, repr=False)


class Answer(_Signal):
    type: Literal[_Kind.ANSWER] = _Kind.ANSWER
    sdp: str = Field(min_length=1, repr=False)


class IceCandidate(_Signal):
    type: Literal[_Kind.CANDIDATE] = _Kind.CANDIDATE
    candidate: str = Field(min_length=1, repr=False)
    sdp_mid: str | None = Field(
        default=None, validation_alias="sdpMid", serialization_alias="sdpMid"
    )
    sdp_mline_index: int | None = Field(
        default=None,
        validation_alias="sdpMLineIndex",
        serialization_alias="sdpMLineIndex",
        ge=0,
        le=65535,
    )
    username_fragment: str | None = Field(
        default=None,
        validation_alias="usernameFragment",
        serialization_alias="usernameFragment",
    )

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        if self.sdp_mid is None and self.sdp_mline_index is None:
            raise ValueError("ICE requires sdpMid or sdpMLineIndex")
        return self


class IceComplete(_Signal):
    type: Literal[_Kind.ICE_COMPLETE] = _Kind.ICE_COMPLETE


type Signal = Annotated[
    Offer | Answer | IceCandidate | IceComplete, Field(discriminator="type")
]
type PeerEvent = Signal | ConnectionState


class Peer(Protocol):
    """The signaling side of one application-owned WebRTC connection."""

    async def set_remote_description(self, description: Offer | Answer) -> None:
        """Apply the browser description and emit an answer for an incoming offer."""
        ...

    async def add_ice_candidate(self, candidate: IceCandidate | None) -> None:
        """Apply a browser candidate, or finish gathering on None."""
        ...

    def events(self) -> AsyncIterator[PeerEvent]:
        """Yield local signals and connection changes in order, ending on release."""
        ...
