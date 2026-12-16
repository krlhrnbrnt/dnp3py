"""Record every link frame the master sends and receives.

`TapChannel` sits between the master runner and the real channel, so the log
shows the bytes that crossed the socket rather than a re-encoding of what the
master meant to send. TCP delivers a byte stream, so `FrameSplitter` cuts it
back into link frames; bytes that are not a frame are kept as junk rather than
dropped, since junk on the wire is exactly what a tester needs to see.

Once a read fails or reaches end of stream, the tap refuses further writes
until it is reopened. A request queued behind the one that saw the failure
would otherwise still go out on a link already known to be dead.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from dnp3.core.crc import compute_crc
from dnp3.datalink.frame import DataLinkFrame
from dnp3.transport_io.channel import Channel, ChannelError, ChannelState, ChannelStatistics

logger = logging.getLogger(__name__)

_START = b"\x05\x64"
_HEADER_SIZE = 10
_BLOCK_SIZE = 16
_CRC_SIZE = 2
# The length octet counts control, destination and source (5 octets) plus the
# user data (IEEE 1815-2012 9.2.4.1.2), so anything below 5 is no frame.
_LENGTH_OVERHEAD = 5
JUNK = "junk"


class Direction(StrEnum):
    """Which way a frame crossed the wire, seen from the master."""

    TX = "TX"
    RX = "RX"


@dataclass(frozen=True)
class RawFrame:
    """Bytes recorded from the wire.

    Attributes:
        direction: TX for master to outstation, RX for the reverse.
        data: The exact wire bytes.
        time: Wall-clock seconds when the bytes were read or written.
        frame: The decoded link frame; None for junk or a frame that failed to decode.
        error: `JUNK` for bytes outside any frame, the decode error for a bad frame, else None.
    """

    direction: Direction
    data: bytes
    time: float
    frame: DataLinkFrame | None
    error: str | None


def _frame_size(length_octet: int) -> int:
    """Wire size of a frame: header, then user data in 16-octet blocks each with a CRC (9.2.3)."""
    user_data = length_octet - _LENGTH_OVERHEAD
    blocks = -(-user_data // _BLOCK_SIZE)
    return _HEADER_SIZE + user_data + _CRC_SIZE * blocks


class FrameSplitter:
    """Cut one direction's byte stream into link frames."""

    def __init__(self, direction: Direction) -> None:
        self._direction = direction
        self._buffer = bytearray()

    def reset(self) -> None:
        """Drop any partial frame."""
        self._buffer.clear()

    def feed(self, data: bytes, time: float) -> list[RawFrame]:
        """Add bytes and return every frame or junk run they complete."""
        self._buffer.extend(data)
        out: list[RawFrame] = []
        while self._buffer:
            start = self._buffer.find(_START)
            if start != 0:
                # A lone trailing 0x05 may be the first half of a start pair.
                cut = len(self._buffer) - (1 if self._buffer.endswith(_START[:1]) else 0) if start < 0 else start
                if cut == 0:
                    break
                out.append(self._junk(cut, time))
                continue
            if len(self._buffer) < _HEADER_SIZE:
                break
            length = self._buffer[2]
            # Trust LENGTH only under a valid header CRC, as the master's parser does; otherwise a
            # corrupted length would swallow the frames that follow it (IEEE 1815-2012 9.2.4).
            header_crc = int.from_bytes(self._buffer[_HEADER_SIZE - _CRC_SIZE : _HEADER_SIZE], "little")
            if length < _LENGTH_OVERHEAD or compute_crc(bytes(self._buffer[: _HEADER_SIZE - _CRC_SIZE])) != header_crc:
                resync = self._buffer.find(_START, 1)
                out.append(self._junk(resync if resync > 0 else _HEADER_SIZE, time))
                continue
            size = _frame_size(length)
            if len(self._buffer) < size:
                break
            raw = bytes(self._buffer[:size])
            del self._buffer[:size]
            try:
                frame: DataLinkFrame | None = DataLinkFrame.from_bytes(raw)
                error = None
            except ValueError as exc:
                frame, error = None, str(exc) or "bad frame"
            out.append(RawFrame(self._direction, raw, time, frame, error))
        return out

    def flush(self, time: float) -> list[RawFrame]:
        """Return leftover bytes as junk."""
        if not self._buffer:
            return []
        return [self._junk(len(self._buffer), time)]

    def _junk(self, size: int, time: float) -> RawFrame:
        raw = bytes(self._buffer[:size])
        del self._buffer[:size]
        return RawFrame(self._direction, raw, time, None, JUNK)


class TapChannel:
    """A `Channel` that records each frame passing through another channel."""

    def __init__(
        self,
        inner: Channel,
        sink: Callable[[RawFrame], None],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._inner = inner
        self._sink = sink
        self._clock = clock
        self._tx = FrameSplitter(Direction.TX)
        self._rx = FrameSplitter(Direction.RX)
        self._failure: str | None = None

    @property
    def inner(self) -> Channel:
        return self._inner

    @property
    def state(self) -> ChannelState:
        return self._inner.state

    @property
    def is_open(self) -> bool:
        return self._inner.is_open

    @property
    def statistics(self) -> ChannelStatistics:
        return self._inner.statistics

    @property
    def local_address(self) -> tuple[str, int] | None:
        address: tuple[str, int] | None = getattr(self._inner, "local_address", None)
        return address

    @property
    def remote_address(self) -> tuple[str, int] | None:
        address: tuple[str, int] | None = getattr(self._inner, "remote_address", None)
        return address

    async def open(self) -> None:
        self._failure = None
        self._tx.reset()
        self._rx.reset()
        await self._inner.open()

    async def close(self) -> None:
        try:
            await self._inner.close()
        finally:
            now = self._clock()
            self._emit(self._tx.flush(now) + self._rx.flush(now))

    async def read(self, max_bytes: int) -> bytes:
        try:
            data = await self._inner.read(max_bytes)
        except ChannelError as exc:
            self._failure = str(exc) or "read failed"
            raise
        if not data:
            self._failure = "end of stream"
        self._record(self._rx, data)
        return data

    async def read_exactly(self, num_bytes: int) -> bytes:
        try:
            data = await self._inner.read_exactly(num_bytes)
        except ChannelError as exc:
            self._failure = str(exc) or "read failed"
            raise
        self._record(self._rx, data)
        return data

    async def write(self, data: bytes) -> int:
        self._refuse_if_failed()
        written = await self._inner.write(data)
        self._record(self._tx, data[:written])
        return written

    async def write_all(self, data: bytes) -> None:
        self._refuse_if_failed()
        await self._inner.write_all(data)
        self._record(self._tx, data)

    def _refuse_if_failed(self) -> None:
        if self._failure is not None:
            raise ChannelError(f"link failed: {self._failure}")

    def _record(self, splitter: FrameSplitter, data: bytes) -> None:
        if data:
            self._emit(splitter.feed(data, self._clock()))

    def _emit(self, frames: list[RawFrame]) -> None:
        # The tap must never change what the master sees, so a failing sink is logged, not raised.
        for frame in frames:
            try:
                self._sink(frame)
            except Exception:
                logger.exception("Frame log sink failed")
