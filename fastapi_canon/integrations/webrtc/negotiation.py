from __future__ import annotations

import asyncio

from fastapi import WebSocketException

from .peer import Answer, ConnectionState, IceCandidate, IceComplete, Offer, Signal

MAX_CANDIDATES = 256


class Negotiation:
    def __init__(
        self,
        deadline: asyncio.Timeout,
        timeout_seconds: float,
        *,
        browser_offers: bool,
        renegotiation: bool,
    ) -> None:
        self._deadline = deadline
        self._timeout_seconds = timeout_seconds
        self._browser_offers = browser_offers
        self._renegotiation = renegotiation
        self._offer = _Description()
        self._answer = _Description()
        self._established = False
        self._connected = False

    def forward(self, signal: Signal, *, from_browser: bool) -> tuple[Signal, ...]:
        offering = from_browser == self._browser_offers
        match signal:
            case Offer():
                can_restart = self._renegotiation and self._answer.sent
                if not offering or (self._offer.sent and not can_restart):
                    raise WebSocketException(1002, "unexpected_description")
                if self._answer.sent:
                    self._offer = self._offer.next_round()
                    self._answer = self._answer.next_round()
                    self._start_deadline()
                return self._offer.describe(signal)
            case Answer():
                if offering or self._answer.sent:
                    raise WebSocketException(1002, "unexpected_description")
                if not self._offer.sent:
                    raise WebSocketException(1002, "answer_before_offer")
                if self._connected:
                    self._deadline.reschedule(None)
                return self._answer.describe(signal)
            case IceCandidate() | IceComplete():
                target = self._offer if offering else self._answer
                return target.trickle(signal)

    def state(self, state: ConnectionState) -> None:
        if state is ConnectionState.CONNECTED:
            if not self._established and not self._answer.sent:
                raise WebSocketException(1011, "premature_connection")
            self._connected = True
            self._established = True
            if self._answer.sent:
                self._deadline.reschedule(None)
        elif state in (
            ConnectionState.NEW,
            ConnectionState.CONNECTING,
            ConnectionState.DISCONNECTED,
        ):
            self._connected = False
            self._start_deadline()

    def _start_deadline(self) -> None:
        if self._deadline.when() is None:
            self._deadline.reschedule(
                asyncio.get_running_loop().time() + self._timeout_seconds
            )


class _Description:
    def __init__(self, *, gathering: bool = False) -> None:
        self.sent = False
        self._gathering = gathering
        self._ended = False
        self._count = 0
        self._pending: list[IceCandidate | IceComplete] = []

    def next_round(self) -> _Description:
        return _Description(gathering=self._gathering)

    def describe(self, signal: Offer | Answer) -> tuple[Signal, ...]:
        self.sent = True
        pending, self._pending = self._pending, []
        return (signal, *pending)

    def trickle(self, signal: IceCandidate | IceComplete) -> tuple[Signal, ...]:
        if self._ended:
            raise WebSocketException(1002, "ice_complete")
        self._count += 1
        if self._count > MAX_CANDIDATES:
            raise WebSocketException(1008, "candidate_limit")
        if self._gathering and self._count == 1 and isinstance(signal, IceComplete):
            self._gathering = False
            return ()
        self._ended = isinstance(signal, IceComplete)
        self._gathering = not self._ended
        if self.sent:
            return (signal,)
        self._pending.append(signal)
        return ()
