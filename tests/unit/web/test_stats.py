"""Communication statistics counted from the logged frames and session events."""

from __future__ import annotations

import pytest

from dnp3.application.builder import (
    build_confirm_request,
    build_integrity_poll,
    build_null_response,
    build_unsolicited_response,
)
from dnp3.core.flags import IIN
from dnp3.web.decode import FragmentDecoder
from dnp3.web.frames import Direction, FrameSplitter
from dnp3.web.stats import CommStats, StatsCollector
from tests.unit.web.wire import fragment_frames, link_frame, request_frames


class Bench:
    """Feeds wire bytes through the same splitter and decoder the session uses."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.stats = StatsCollector(clock=lambda: self.now)
        self.splitters = {d: FrameSplitter(d) for d in Direction}
        self.decoders = {d: FragmentDecoder(d) for d in Direction}

    def feed(self, data: bytes, direction: Direction, at: float) -> None:
        for raw in self.splitters[direction].feed(data, at):
            self.stats.frame(raw, self.decoders[direction].decode(raw))

    def request(self, at: float, seq: int = 1) -> None:
        for data in request_frames(build_integrity_poll(seq=seq)):
            self.feed(data, Direction.TX, at)

    def response(self, at: float, seq: int = 1, iin: IIN | None = None) -> None:
        for data in fragment_frames(build_null_response(iin=iin, seq=seq).to_bytes(), from_master=False):
            self.feed(data, Direction.RX, at)


def test_starts_at_zero_since_creation() -> None:
    bench = Bench()
    assert bench.stats.snapshot() == CommStats(since=1000.0)


def test_request_and_response_are_counted_and_timed() -> None:
    bench = Bench()
    bench.request(at=1.0)
    bench.response(at=1.25)
    bench.request(at=2.0, seq=2)
    bench.response(at=2.05, seq=2)
    stats = bench.stats.snapshot()
    assert (stats.frames_sent, stats.frames_received) == (2, 2)
    assert (stats.requests, stats.responses) == (2, 2)
    assert stats.response_ms_last == pytest.approx(50.0)
    timings = (stats.response_ms_min, stats.response_ms_max, stats.response_ms_avg)
    assert timings == pytest.approx((50.0, 250.0, 150.0))


def test_confirms_are_not_requests() -> None:
    bench = Bench()
    for data in request_frames(build_confirm_request(seq=3)):
        bench.feed(data, Direction.TX, 1.0)
    stats = bench.stats.snapshot()
    assert (stats.requests, stats.confirms_sent) == (0, 1)


def test_unsolicited_counted_apart_and_not_timed() -> None:
    bench = Bench()
    bench.request(at=1.0)
    app = build_unsolicited_response(objects=(), seq=0).to_bytes()
    for data in fragment_frames(app, from_master=False):
        bench.feed(data, Direction.RX, 1.1)
    stats = bench.stats.snapshot()
    assert (stats.unsolicited, stats.responses, stats.response_ms_last) == (1, 0, None)


def test_refusals_counted() -> None:
    bench = Bench()
    bench.request(at=1.0)
    bench.response(at=1.1, iin=IIN.OBJECT_UNKNOWN)
    assert bench.stats.snapshot().refused == 1


def test_bad_frames_and_undecodable_fragments_counted() -> None:
    bench = Bench()
    bench.feed(b"\x01\x02\x03", Direction.RX, 1.0)
    bench.feed(link_frame(b"\xc0\xff\xff", from_master=False), Direction.RX, 1.0)
    stats = bench.stats.snapshot()
    assert (stats.bad_frames, stats.malformed) == (1, 1)


def test_session_events_counted() -> None:
    bench = Bench()
    bench.stats.connected()
    bench.stats.timeout()
    bench.stats.dropped()
    stats = bench.stats.snapshot()
    assert (stats.connects, stats.timeouts, stats.link_drops) == (1, 1, 1)


def test_a_timeout_ends_the_wait_for_a_response() -> None:
    bench = Bench()
    bench.request(at=1.0)
    bench.stats.timeout()
    bench.response(at=9.0)
    assert bench.stats.snapshot().response_ms_last is None


def test_reset_starts_again_from_now() -> None:
    bench = Bench()
    bench.request(at=1.0)
    bench.response(at=1.1)
    bench.now = 2000.0
    bench.stats.reset()
    assert bench.stats.snapshot() == CommStats(since=2000.0)
