"""Splitting the wire byte stream into link frames, and the recording channel."""

from __future__ import annotations

import contextlib

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dnp3.transport_io.channel import ChannelError
from dnp3.transport_io.simulator import create_channel_pair
from dnp3.web.frames import Direction, FrameSplitter, RawFrame, TapChannel
from tests.unit.web.wire import link_frame, reset_link

F1 = reset_link()
F2 = link_frame(bytes(range(40)), from_master=False)


@pytest.fixture
def splitter() -> FrameSplitter:
    return FrameSplitter(Direction.RX)


def test_two_frames_in_one_read(splitter: FrameSplitter) -> None:
    frames = splitter.feed(F1 + F2, 1.0)
    assert [f.data for f in frames] == [F1, F2]
    assert all(f.frame is not None and f.error is None for f in frames)
    assert frames[0].direction is Direction.RX and frames[0].time == 1.0


def test_frame_split_across_reads(splitter: FrameSplitter) -> None:
    assert splitter.feed(F2[:7], 1.0) == []
    assert splitter.feed(F2[7:20], 1.5) == []
    frames = splitter.feed(F2[20:], 2.0)
    assert [f.data for f in frames] == [F2]
    assert frames[0].time == 2.0


def test_junk_before_frame(splitter: FrameSplitter) -> None:
    frames = splitter.feed(b"\x00\x01" + F1, 1.0)
    assert frames[0].error == "junk" and frames[0].data == b"\x00\x01" and frames[0].frame is None
    assert frames[1].data == F1


def test_bad_crc_is_kept(splitter: FrameSplitter) -> None:
    bad = F2[:-1] + bytes([F2[-1] ^ 0xFF])
    [frame] = splitter.feed(bad, 1.0)
    assert frame.frame is None and frame.error and frame.error != "junk"
    assert frame.data == bad


def test_too_short_length_is_junk(splitter: FrameSplitter) -> None:
    bogus = b"\x05\x64\x02" + bytes(7)
    frames = splitter.feed(bogus + F1, 1.0)
    assert b"".join(f.data for f in frames) == bogus + F1
    assert frames[-1].data == F1 and frames[-1].frame is not None
    assert all(f.error == "junk" for f in frames[:-1])


def test_flush_emits_leftover(splitter: FrameSplitter) -> None:
    splitter.feed(F1[:5], 1.0)
    [frame] = splitter.flush(2.0)
    assert frame.data == F1[:5] and frame.error == "junk"
    assert splitter.flush(3.0) == []


def test_reset_drops_partial(splitter: FrameSplitter) -> None:
    splitter.feed(F1[:5], 1.0)
    splitter.reset()
    assert [f.data for f in splitter.feed(F1, 2.0)] == [F1]


frame_strategy = st.binary(max_size=250).map(lambda data: link_frame(data, from_master=False))


@given(st.lists(frame_strategy, min_size=1, max_size=5), st.data())
def test_any_chunking_yields_same_frames(frames: list[bytes], data: st.DataObject) -> None:
    stream = b"".join(frames)
    cuts = sorted(data.draw(st.lists(st.integers(0, len(stream)), max_size=8)))
    splitter = FrameSplitter(Direction.RX)
    collected: list[RawFrame] = []
    start = 0
    for cut in [*cuts, len(stream)]:
        collected.extend(splitter.feed(stream[start:cut], 0.0))
        start = cut
    assert [f.data for f in collected] == frames


async def test_tap_records_both_directions_and_passes_bytes() -> None:
    a, b = create_channel_pair()
    seen: list[RawFrame] = []
    tap = TapChannel(a, seen.append, clock=lambda: 5.0)
    await tap.open()
    await b.open()
    assert await tap.write(F1) == len(F1)
    assert await b.read(1024) == F1
    await b.write_all(F2)
    assert await tap.read(1024) == F2
    assert [(f.direction, f.data, f.time) for f in seen] == [(Direction.TX, F1, 5.0), (Direction.RX, F2, 5.0)]
    assert tap.is_open and tap.state is a.state and tap.statistics is a.statistics
    await tap.close()
    await b.close()


async def test_tap_read_exactly_and_write_all() -> None:
    a, b = create_channel_pair()
    seen: list[RawFrame] = []
    tap = TapChannel(a, seen.append)
    await tap.open()
    await b.open()
    await tap.write_all(F2)
    assert await b.read_exactly(len(F2)) == F2
    await b.write_all(F1)
    assert await tap.read_exactly(len(F1)) == F1
    assert [f.direction for f in seen] == [Direction.TX, Direction.RX]


async def test_close_flushes_partial_frame() -> None:
    a, b = create_channel_pair()
    seen: list[RawFrame] = []
    tap = TapChannel(a, seen.append)
    await tap.open()
    await b.open()
    await b.write_all(F1[:4])
    await tap.read(1024)
    await tap.close()
    assert [(f.direction, f.data, f.error) for f in seen] == [(Direction.RX, F1[:4], "junk")]


async def test_sink_error_does_not_reach_caller() -> None:
    a, b = create_channel_pair()

    def sink(frame: RawFrame) -> None:
        raise RuntimeError("boom")

    tap = TapChannel(a, sink)
    await tap.open()
    await b.open()
    assert await tap.write(F1) == len(F1)


def test_addresses_pass_through() -> None:
    a, _ = create_channel_pair()
    tap = TapChannel(a, lambda frame: None)
    assert tap.local_address == getattr(a, "local_address", None)
    assert tap.remote_address is None


class FailingRead:
    """A channel whose reads fail or end, and which records writes."""

    def __init__(self, result: bytes | Exception) -> None:
        self.result = result
        self.written: list[bytes] = []
        self.is_open = True

    async def open(self) -> None:
        self.is_open = True

    async def close(self) -> None:
        self.is_open = False

    async def read(self, max_bytes: int) -> bytes:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    async def write_all(self, data: bytes) -> None:
        self.written.append(data)


@pytest.mark.parametrize("result", [ChannelError("reset by peer"), b""])
async def test_no_writes_after_the_link_failed(result: bytes | Exception) -> None:
    inner = FailingRead(result)
    tap = TapChannel(inner, lambda frame: None)  # type: ignore[arg-type]
    with contextlib.suppress(ChannelError):
        await tap.read(1024)
    with pytest.raises(ChannelError):
        await tap.write(F1)
    with pytest.raises(ChannelError):
        await tap.write_all(F1)
    assert inner.written == []
    await tap.open()
    await tap.write_all(F1)
    assert inner.written == [F1]


def test_bad_header_crc_resyncs_on_the_next_frame(splitter: FrameSplitter) -> None:
    # A corrupted header must not be trusted for its length: the master's parser
    # drops it and finds the next frame, so the log must show that frame too.
    bad_header = bytes.fromhex("0564ff4401000a00aabb")
    frames = splitter.feed(bad_header + F2, 1.0)
    assert [f.data for f in frames] == [bad_header, F2]
    assert frames[0].error == "junk" and frames[1].frame is not None
