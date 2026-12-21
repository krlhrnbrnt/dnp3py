"""The bounded frame log."""

from __future__ import annotations

from dnp3.web.decode import FrameDecode, TreeNode
from dnp3.web.framelog import EntryKind, FrameLog, LogEntry
from dnp3.web.frames import Direction, FrameSplitter, RawFrame
from tests.unit.web.wire import reset_link

DECODE = FrameDecode("RESET_LINK_STATE 1->10", (TreeNode("Link: x"),))


def frame(direction: Direction = Direction.TX, time: float = 1.0) -> RawFrame:
    [raw] = FrameSplitter(direction).feed(reset_link(), time)
    return raw


def test_frame_entry_fields() -> None:
    log = FrameLog()
    entry = log.add_frame(frame(time=2.5), DECODE)
    assert entry == LogEntry(
        number=1,
        time=2.5,
        kind=EntryKind.FRAME,
        direction=Direction.TX,
        data=reset_link(),
        summary=DECODE.summary,
        tree=DECODE.tree,
        error=False,
    )
    assert log.get(1) == entry and log.get(2) is None


def test_numbers_increase_and_survive_clear() -> None:
    log = FrameLog()
    log.add_event("connected", 1.0)
    log.add_event("x", 1.0)
    log.clear()
    assert log.entries() == []
    assert log.add_event("again", 2.0).number == 3


def test_oldest_dropped_past_max() -> None:
    log = FrameLog(max_entries=3)
    for i in range(5):
        log.add_event(str(i), float(i))
    assert [e.number for e in log.entries()] == [3, 4, 5]
    assert log.get(1) is None and log.get(4) is not None


def test_entries_before_and_limit() -> None:
    log = FrameLog()
    for i in range(10):
        log.add_event(str(i), float(i))
    assert [e.number for e in log.entries(before=6, limit=2)] == [4, 5]
    assert [e.number for e in log.entries(limit=3)] == [8, 9, 10]
    assert [e.number for e in log.entries(before=3)] == [1, 2]


def test_subscriber_gets_each_entry_and_can_unsubscribe() -> None:
    log = FrameLog()
    seen: list[LogEntry] = []
    unsubscribe = log.subscribe(seen.append)
    log.add_event("a", 1.0)
    log.add_frame(frame(), DECODE)
    unsubscribe()
    log.add_event("b", 1.0)
    assert [e.number for e in seen] == [1, 2]


def test_last_rx_number_tracks_rx_frames_only() -> None:
    log = FrameLog()
    assert log.last_rx_number is None
    log.add_frame(frame(Direction.RX), DECODE)
    log.add_frame(frame(Direction.TX), DECODE)
    log.add_event("e", 1.0)
    assert log.last_rx_number == 1


def test_junk_frame_and_error_event_marked_error() -> None:
    log = FrameLog()
    junk = RawFrame(Direction.RX, b"\x00", 1.0, None, "junk")
    assert log.add_frame(junk, FrameDecode("junk, 1 bytes", ())).error
    event = log.add_event("link lost", 1.0, error=True)
    assert event.error and event.kind is EntryKind.EVENT and event.direction is None and event.data == b""


def test_next_number_is_the_number_the_next_entry_gets() -> None:
    log = FrameLog()
    assert log.next_number == 1
    entry = log.add_event("x", 0.0)
    assert entry.number == 1 and log.next_number == 2
    log.clear()
    assert log.next_number == 2
