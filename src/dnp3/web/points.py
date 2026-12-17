"""Point table rows built from the values the master reports.

Points appear as the outstation reports them, so no point list has to be set
up before exploring a device.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import IntFlag, StrEnum
from typing import Union

from dnp3.core.flags import AnalogQuality, BinaryQuality, CounterQuality, DoubleBitQuality
from dnp3.master.double_bit import DoubleBitValue
from dnp3.master.handler import AnalogValue, BinaryValue, CounterValue, DefaultSOEHandler, HeaderInfo, ResponseInfo
from dnp3.master.octet_string import OctetStringValue


class PointType(StrEnum):
    BINARY_INPUT = "binary_input"
    DOUBLE_BIT = "double_bit"
    BINARY_OUTPUT = "binary_output"
    ANALOG_INPUT = "analog_input"
    ANALOG_OUTPUT = "analog_output"
    COUNTER = "counter"
    FROZEN_COUNTER = "frozen_counter"
    OCTET_STRING = "octet_string"


_ORDER = {point_type: position for position, point_type in enumerate(PointType)}


@dataclass(frozen=True)
class PointRow:
    """One row of a point table.

    Attributes:
        value: The value; a double-bit state name, or an octet string as quoted text or hex.
        flags: Names of the set quality flags; empty when the variation carries none.
        timestamp: Event time as Unix seconds, or None.
        timestamp_quality: Name of the timestamp's `TimestampQuality`.
        source: "static", "event" or "unsolicited".
        group: Object group the value arrived in; 0 when unknown.
        variation: Object variation the value arrived in.
        frame: Log number of the received frame that carried the value.
        changed: True when value or flags differ from the previous report of this point.
    """

    type: PointType
    index: int
    value: bool | int | float | str
    flags: tuple[str, ...]
    timestamp: float | None
    timestamp_quality: str
    source: str
    group: int
    variation: int
    frame: int | None
    changed: bool


_Value = Union[BinaryValue, AnalogValue, CounterValue, DoubleBitValue, OctetStringValue]  # noqa: UP007


def _flag_names(quality: int, flags: type[IntFlag], header: HeaderInfo | None, ignore: int = 0) -> tuple[str, ...]:
    if header is not None and not header.flags_valid:
        return ()
    return tuple(str(flag.name) for flag in flags if flag.value & quality & ~ignore)


def _octets(data: bytes) -> str:
    """Quoted text when every octet is printable ASCII, else hex.

    Group 110 carries arbitrary octets (IEEE 1815-2012 A.47), though devices
    mostly put text there. The quotes tell text such as "01 02" apart from hex.
    """
    if data.isascii() and (text := data.decode("ascii")).isprintable():
        return f'"{text}"'
    return data.hex(" ")


def _source(header: HeaderInfo | None, info: ResponseInfo) -> str:
    if info.is_unsolicited:
        return "unsolicited"
    return "event" if header is not None and header.is_event else "static"


class PointStore(DefaultSOEHandler):
    """A `DefaultSOEHandler` that also reports each update as table rows."""

    def __init__(
        self,
        on_update: Callable[[list[PointRow]], None],
        last_rx_frame: Callable[[], int | None],
    ) -> None:
        super().__init__()
        self._on_update = on_update
        self._last_rx_frame = last_rx_frame
        self._rows: dict[tuple[PointType, int], PointRow] = {}

    def rows(self) -> list[PointRow]:
        return sorted(self._rows.values(), key=lambda row: (_ORDER[row.type], row.index))

    def clear(self) -> None:
        super().clear()
        self._rows.clear()

    def on_binary_input(self, values: list[BinaryValue], info: ResponseInfo) -> None:
        super().on_binary_input(values, info)
        self._emit(PointType.BINARY_INPUT, values, info)

    def on_binary_output(self, values: list[BinaryValue], info: ResponseInfo) -> None:
        super().on_binary_output(values, info)
        self._emit(PointType.BINARY_OUTPUT, values, info)

    def on_analog_input(self, values: list[AnalogValue], info: ResponseInfo) -> None:
        super().on_analog_input(values, info)
        self._emit(PointType.ANALOG_INPUT, values, info)

    def on_analog_output(self, values: list[AnalogValue], info: ResponseInfo) -> None:
        super().on_analog_output(values, info)
        self._emit(PointType.ANALOG_OUTPUT, values, info)

    def on_counter(self, values: list[CounterValue], info: ResponseInfo) -> None:
        super().on_counter(values, info)
        self._emit(PointType.COUNTER, values, info)

    def on_frozen_counter(self, values: list[CounterValue], info: ResponseInfo) -> None:
        super().on_frozen_counter(values, info)
        self._emit(PointType.FROZEN_COUNTER, values, info)

    def on_double_bit_input(self, values: list[DoubleBitValue], info: ResponseInfo) -> None:
        super().on_double_bit_input(values, info)
        self._emit(PointType.DOUBLE_BIT, values, info)

    def on_octet_string(self, values: list[OctetStringValue], info: ResponseInfo) -> None:
        super().on_octet_string(values, info)
        self._emit(PointType.OCTET_STRING, values, info)

    def _emit(self, point_type: PointType, values: Sequence[_Value], info: ResponseInfo) -> None:
        frame = self._last_rx_frame()
        batch = []
        for value in values:
            row = self._row(point_type, value, info, frame)
            previous = self._rows.get((point_type, value.index))
            changed = previous is not None and (previous.value, previous.flags) != (row.value, row.flags)
            if changed:
                row = replace(row, changed=True)
            self._rows[(point_type, value.index)] = row
            batch.append(row)
        if batch:
            self._on_update(batch)

    @staticmethod
    def _row(point_type: PointType, value: _Value, info: ResponseInfo, frame: int | None) -> PointRow:
        header = value.header
        rendered: bool | int | float | str
        flags: tuple[str, ...] = ()
        timestamp = None
        timestamp_quality = "INVALID"
        if isinstance(value, OctetStringValue):
            rendered = _octets(value.value)
        else:
            if isinstance(value, DoubleBitValue):
                rendered = value.state.name
                flags = _flag_names(
                    value.quality, DoubleBitQuality, header, DoubleBitQuality.STATE_BIT_0 | DoubleBitQuality.STATE_BIT_1
                )
            elif isinstance(value, BinaryValue):
                rendered = value.value
                # The state bit is shown as the value, not as a flag.
                flags = _flag_names(value.quality, BinaryQuality, header, BinaryQuality.STATE)
            elif isinstance(value, AnalogValue):
                rendered = value.value
                flags = _flag_names(value.quality, AnalogQuality, header)
            else:
                rendered = value.value
                flags = _flag_names(value.quality, CounterQuality, header)
            if value.timestamp is not None:
                timestamp = value.timestamp.timestamp()
            timestamp_quality = value.timestamp_quality.name
        return PointRow(
            type=point_type,
            index=value.index,
            value=rendered,
            flags=flags,
            timestamp=timestamp,
            timestamp_quality=timestamp_quality,
            source=_source(header, info),
            group=header.group if header is not None else 0,
            variation=header.variation if header is not None else 0,
            frame=frame,
            changed=False,
        )
