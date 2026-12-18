"""Point table rows built from the master's values."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from dnp3.core.enums import FunctionCode
from dnp3.core.flags import IIN, AnalogQuality, BinaryQuality, DoubleBitState
from dnp3.master.double_bit import DoubleBitValue
from dnp3.master.handler import AnalogValue, BinaryValue, CounterValue, HeaderInfo, ResponseInfo, TimestampQuality
from dnp3.master.octet_string import OctetStringValue
from dnp3.web.points import PointRow, PointStore, PointType, history_csv

STATIC = HeaderInfo(group=30, variation=1, qualifier=0, header_index=0, is_event=False, flags_valid=True)
EVENT = HeaderInfo(group=32, variation=3, qualifier=0x28, header_index=0, is_event=True, flags_valid=True)
NO_FLAGS = HeaderInfo(group=30, variation=3, qualifier=0, header_index=0, is_event=False, flags_valid=False)
INFO = ResponseInfo(function=FunctionCode.RESPONSE, iin=IIN(0), sequence=1)
UNSOLICITED = ResponseInfo(function=FunctionCode.UNSOLICITED_RESPONSE, iin=IIN(0), sequence=1, is_unsolicited=True)


class Recorder:
    def __init__(self) -> None:
        self.batches: list[list[PointRow]] = []
        self.frame: int | None = 7
        self.now = 100.0

    def store(self, history_limit: int = 1000) -> PointStore:
        return PointStore(self.batches.append, lambda: self.frame, clock=lambda: self.now, history_limit=history_limit)


def test_analog_row_fields() -> None:
    rec = Recorder()
    store = rec.store()
    store.on_analog_input([AnalogValue(3, 12.5, AnalogQuality.ONLINE, header=STATIC)], INFO)
    assert rec.batches == [
        [
            PointRow(
                type=PointType.ANALOG_INPUT,
                index=3,
                value=12.5,
                flags=("ONLINE",),
                timestamp=None,
                timestamp_quality="INVALID",
                source="static",
                group=30,
                variation=1,
                frame=7,
                changed=False,
                received=100.0,
            )
        ]
    ]
    assert store.analog_inputs[3].value == 12.5


def test_unsolicited_source() -> None:
    rec = Recorder()
    rec.store().on_binary_input(
        [BinaryValue(0, True, BinaryQuality.ONLINE | BinaryQuality.STATE, header=EVENT)], UNSOLICITED
    )
    [[row]] = rec.batches
    assert row.source == "unsolicited" and row.value is True
    assert row.flags == ("ONLINE",)


def test_event_source_and_timestamp() -> None:
    rec = Recorder()
    stamp = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    value = CounterValue(1, 42, 1, stamp, TimestampQuality.SYNCHRONIZED, header=EVENT)
    rec.store().on_counter([value], INFO)
    [[row]] = rec.batches
    assert row.source == "event" and row.type is PointType.COUNTER
    assert row.timestamp == stamp.timestamp() and row.timestamp_quality == "SYNCHRONIZED"


def test_changed_only_on_value_or_flag_change() -> None:
    rec = Recorder()
    store = rec.store()
    online = AnalogQuality.ONLINE
    store.on_analog_input([AnalogValue(0, 1.0, online, header=STATIC)], INFO)
    store.on_analog_input([AnalogValue(0, 1.0, online, header=STATIC)], INFO)
    store.on_analog_input([AnalogValue(0, 2.0, online, header=STATIC)], INFO)
    store.on_analog_input([AnalogValue(0, 2.0, online | AnalogQuality.COMM_LOST, header=STATIC)], INFO)
    assert [batch[0].changed for batch in rec.batches] == [False, False, True, True]


def test_each_point_type() -> None:
    rec = Recorder()
    store = rec.store()
    store.on_binary_output([BinaryValue(1, False, header=STATIC)], INFO)
    store.on_analog_output([AnalogValue(2, 3.0, header=STATIC)], INFO)
    store.on_frozen_counter([CounterValue(4, 9, header=STATIC)], INFO)
    store.on_double_bit_input([DoubleBitValue(5, DoubleBitState.ON, header=STATIC)], INFO)
    store.on_octet_string([OctetStringValue(6, b"\x01\xab", header=STATIC)], INFO)
    rows = {row.type: row for batch in rec.batches for row in batch}
    assert rows[PointType.BINARY_OUTPUT].value is False
    assert rows[PointType.ANALOG_OUTPUT].value == 3.0
    assert rows[PointType.FROZEN_COUNTER].value == 9
    assert rows[PointType.DOUBLE_BIT].value == "ON"
    assert rows[PointType.OCTET_STRING].value == "01 ab"
    assert rows[PointType.OCTET_STRING].flags == ()


@pytest.mark.parametrize(
    ("data", "shown"),
    [
        (b"Test", '"Test"'),
        (b"01 02", '"01 02"'),
        (b"", '""'),
        (b"Te\x00t", "54 65 00 74"),
        (b"caf\xc3\xa9", "63 61 66 c3 a9"),
        (b"\x7f", "7f"),
    ],
)
def test_octet_string_shown_as_text_when_printable(data: bytes, shown: str) -> None:
    rec = Recorder()
    rec.store().on_octet_string([OctetStringValue(0, data, header=STATIC)], INFO)
    assert rec.batches[0][0].value == shown


def test_no_flags_when_variation_has_none() -> None:
    rec = Recorder()
    rec.store().on_analog_input([AnalogValue(0, 1.0, AnalogQuality.ONLINE, header=NO_FLAGS)], INFO)
    assert rec.batches[0][0].flags == ()


def test_value_without_header() -> None:
    rec = Recorder()
    rec.frame = None
    rec.store().on_analog_input([AnalogValue(0, 1.0)], INFO)
    row = rec.batches[0][0]
    assert (row.group, row.variation, row.source, row.frame) == (0, 0, "static", None)


def test_rows_sorted_and_clear() -> None:
    rec = Recorder()
    store = rec.store()
    store.on_analog_input([AnalogValue(5, 1.0, header=STATIC), AnalogValue(1, 1.0, header=STATIC)], INFO)
    store.on_binary_input([BinaryValue(9, True, header=STATIC)], INFO)
    assert [(r.type, r.index) for r in store.rows()] == [
        (PointType.BINARY_INPUT, 9),
        (PointType.ANALOG_INPUT, 1),
        (PointType.ANALOG_INPUT, 5),
    ]
    store.clear()
    assert store.rows() == [] and store.analog_inputs == {}


def test_history_keeps_every_report_oldest_first() -> None:
    rec = Recorder()
    store = rec.store()
    store.on_analog_input([AnalogValue(3, 1.0, AnalogQuality.ONLINE, header=STATIC)], INFO)
    rec.now = 101.0
    store.on_analog_input([AnalogValue(3, 2.0, AnalogQuality.ONLINE, header=EVENT)], INFO)
    store.on_analog_input([AnalogValue(4, 9.0, AnalogQuality.ONLINE, header=STATIC)], INFO)
    history = store.history(PointType.ANALOG_INPUT, 3)
    assert [(row.value, row.source, row.received) for row in history] == [(1.0, "static", 100.0), (2.0, "event", 101.0)]
    assert history[1].changed
    assert store.history(PointType.ANALOG_INPUT, 5) == []


def test_history_keeps_the_latest_reports_up_to_its_limit() -> None:
    rec = Recorder()
    store = rec.store(history_limit=3)
    for value in range(5):
        store.on_counter([CounterValue(0, value, 1)], INFO)
    assert [row.value for row in store.history(PointType.COUNTER, 0)] == [2, 3, 4]


def test_clear_forgets_history() -> None:
    rec = Recorder()
    store = rec.store()
    store.on_counter([CounterValue(0, 1, 1)], INFO)
    store.clear()
    assert store.history(PointType.COUNTER, 0) == []


def test_history_csv() -> None:
    rec = Recorder()
    store = rec.store()
    event_time = datetime(2026, 12, 18, 9, 30, 0, 250000, tzinfo=UTC)
    store.on_analog_input(
        [
            AnalogValue(
                3,
                2.5,
                AnalogQuality.ONLINE | AnalogQuality.OVER_RANGE,
                event_time,
                TimestampQuality.SYNCHRONIZED,
                header=EVENT,
            )
        ],
        INFO,
    )
    rec.frame = None
    store.on_analog_input([AnalogValue(3, 3.0, AnalogQuality.ONLINE, header=STATIC)], UNSOLICITED)
    lines = history_csv(store.history(PointType.ANALOG_INPUT, 3)).splitlines()
    assert lines[0] == "received,value,flags,event_time,time_quality,source,object,frame"
    assert lines[1] == (
        "1970-01-01T00:01:40.000Z,2.5,ONLINE OVER_RANGE,2026-12-18T09:30:00.250Z,SYNCHRONIZED,event,g32v3,7"
    )
    assert lines[2] == "1970-01-01T00:01:40.000Z,3.0,ONLINE,,INVALID,unsolicited,g30v1,"


def _report(store: PointStore, *indexes: int, value: float = 1.0) -> None:
    store.on_analog_input([AnalogValue(i, value, AnalogQuality.ONLINE, header=STATIC) for i in indexes], INFO)


def test_points_an_integrity_poll_leaves_out_go_stale() -> None:
    rec = Recorder()
    store = rec.store()
    _report(store, 0, 1)
    poll = store.begin_integrity()
    _report(store, 0)
    rec.batches.clear()
    store.end_integrity(poll, completed=True)
    [batch] = rec.batches
    assert [(row.index, row.stale, row.changed) for row in batch] == [(1, True, False)]
    assert [(row.index, row.stale) for row in store.rows()] == [(0, False), (1, True)]
    assert len(store.history(PointType.ANALOG_INPUT, 1)) == 1


def test_failed_integrity_poll_marks_nothing() -> None:
    rec = Recorder()
    store = rec.store()
    _report(store, 0, 1)
    poll = store.begin_integrity()
    rec.batches.clear()
    store.end_integrity(poll, completed=False)
    assert rec.batches == []
    assert not any(row.stale for row in store.rows())


def test_a_new_report_clears_stale() -> None:
    rec = Recorder()
    store = rec.store()
    _report(store, 1)
    store.end_integrity(store.begin_integrity(), completed=True)
    _report(store, 1)
    assert not store.rows()[0].stale


def test_stale_points_are_not_marked_again() -> None:
    rec = Recorder()
    store = rec.store()
    _report(store, 1)
    for _ in range(2):
        poll = store.begin_integrity()
        rec.batches.clear()
        store.end_integrity(poll, completed=True)
    assert rec.batches == []


def test_overlapping_integrity_polls_each_judge_their_own_reports() -> None:
    rec = Recorder()
    store = rec.store()
    _report(store, 0, 1)
    first = store.begin_integrity()
    _report(store, 0, 1)
    second = store.begin_integrity()
    _report(store, 0)
    store.end_integrity(first, completed=True)
    assert not any(row.stale for row in store.rows())
    store.end_integrity(second, completed=True)
    assert [(row.index, row.stale) for row in store.rows()] == [(0, False), (1, True)]
