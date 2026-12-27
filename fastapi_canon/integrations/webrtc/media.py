from dataclasses import dataclass

from fastapi_canon.errors import FeatureConfigurationError

from .signaling import Direction


@dataclass(frozen=True, slots=True)
class Send:
    pass


@dataclass(frozen=True, slots=True)
class Receive:
    pass


@dataclass(frozen=True, slots=True)
class Duplex:
    pass


type Media = Send | Receive | Duplex


def direction(media: object) -> Direction:
    match media:
        case None:
            return "inactive"
        case Send():
            return "sendonly"
        case Receive():
            return "recvonly"
        case Duplex():
            return "sendrecv"
    raise FeatureConfigurationError(
        "Use Send(), Receive() or Duplex() for WebRTC audio and video, or omit it"
    )
