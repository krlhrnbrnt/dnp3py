"""Communication statistics for the web master's link.

Counted from the frames the tap records, so they describe what crossed the
wire, plus the session events the wire does not show: connects, drops and
response timeouts. They run across connections until reset, so a soak test
can be read off at the end.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from dnp3.core.enums import FunctionCode
from dnp3.core.flags import IIN
from dnp3.web.decode import FrameDecode
from dnp3.web.frames import Direction, RawFrame

# IIN2 bits an outstation sets when it did not carry out a request (IEEE 1815-2012 4.2.2.7.2).
_REFUSED = IIN.NO_FUNC_CODE_SUPPORT | IIN.OBJECT_UNKNOWN | IIN.PARAMETER_ERROR
_MS = 1000.0


@dataclass(frozen=True)
class CommStats:
    """Counts since `since`.

    Attributes:
        since: Wall-clock seconds when counting started or was last reset.
        connects: Links opened.
        link_drops: Links lost without the user disconnecting.
        frames_sent: Link frames the master sent.
        frames_received: Link frames the master received, bad ones included.
        bad_frames: Received bytes that were no frame, or a frame that failed its CRC.
        malformed: Received fragments whose transport or application layer would
            not decode, or whose objects were cut short.
        requests: Application requests the master sent, confirms left out.
        confirms_sent: Application confirms the master sent.
        responses: Solicited response fragments received.
        unsolicited: Unsolicited response fragments received.
        refused: Responses whose IIN said the outstation did not carry out the request.
        timeouts: Requests that got no response in time.
        response_ms_last: Time from a request to the first fragment of its
            response, for the latest answered request; None before the first.
        response_ms_min: Shortest such time.
        response_ms_max: Longest such time.
        response_ms_avg: Mean of those times.
    """

    since: float
    connects: int = 0
    link_drops: int = 0
    frames_sent: int = 0
    frames_received: int = 0
    bad_frames: int = 0
    malformed: int = 0
    requests: int = 0
    confirms_sent: int = 0
    responses: int = 0
    unsolicited: int = 0
    refused: int = 0
    timeouts: int = 0
    response_ms_last: float | None = None
    response_ms_min: float | None = None
    response_ms_max: float | None = None
    response_ms_avg: float | None = None


class StatsCollector:
    """Keeps `CommStats` up to date from frames and session events."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._counts: dict[str, int] = {}
        self._since = 0.0
        self._pending: float | None = None
        self.reset()

    def reset(self) -> None:
        self._since = self._clock()
        self._counts = dict.fromkeys(
            (
                "connects",
                "link_drops",
                "frames_sent",
                "frames_received",
                "bad_frames",
                "malformed",
                "requests",
                "confirms_sent",
                "responses",
                "unsolicited",
                "refused",
                "timeouts",
            ),
            0,
        )
        self._pending = None
        self._total_ms = 0.0
        self._last_ms: float | None = None
        self._min_ms: float | None = None
        self._max_ms: float | None = None
        self._answered = 0

    def snapshot(self) -> CommStats:
        avg = self._total_ms / self._answered if self._answered else None
        return CommStats(
            since=self._since,
            **self._counts,
            response_ms_last=self._last_ms,
            response_ms_min=self._min_ms,
            response_ms_max=self._max_ms,
            response_ms_avg=avg,
        )

    def connected(self) -> None:
        self._counts["connects"] += 1

    def dropped(self) -> None:
        self._counts["link_drops"] += 1
        self._pending = None

    def timeout(self) -> None:
        self._counts["timeouts"] += 1
        # A late answer to the timed-out request would otherwise be timed from it.
        self._pending = None

    def frame(self, raw: RawFrame, decode: FrameDecode) -> None:
        if raw.direction is Direction.TX:
            self._counts["frames_sent"] += 1
            self._sent(raw, decode)
            return
        self._counts["frames_received"] += 1
        if raw.frame is None:
            self._counts["bad_frames"] += 1
        if decode.malformed:
            self._counts["malformed"] += 1
        self._received(raw, decode)

    def _sent(self, raw: RawFrame, decode: FrameDecode) -> None:
        if decode.function is FunctionCode.CONFIRM:
            self._counts["confirms_sent"] += 1
        elif decode.function is not None:
            self._counts["requests"] += 1
            self._pending = raw.time

    def _received(self, raw: RawFrame, decode: FrameDecode) -> None:
        if decode.function is FunctionCode.UNSOLICITED_RESPONSE:
            self._counts["unsolicited"] += 1
        elif decode.function is FunctionCode.RESPONSE:
            self._counts["responses"] += 1
            if decode.iin is not None and decode.iin & _REFUSED:
                self._counts["refused"] += 1
            if self._pending is not None and decode.control is not None and decode.control.fir:
                self._answer((raw.time - self._pending) * _MS)

    def _answer(self, elapsed_ms: float) -> None:
        self._pending = None
        self._answered += 1
        self._total_ms += elapsed_ms
        self._last_ms = elapsed_ms
        self._min_ms = elapsed_ms if self._min_ms is None else min(self._min_ms, elapsed_ms)
        self._max_ms = elapsed_ms if self._max_ms is None else max(self._max_ms, elapsed_ms)
