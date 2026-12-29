from dataclasses import dataclass


@dataclass(frozen=True, slots=True, kw_only=True)
class Event[T]:
    data: T
    event: str | None = None
    id: str | None = None
