"""Logged frames and link events, in a bounded buffer.

Entry numbers never repeat, also across a clear, so a browser that still holds
an old number can never be shown a different entry under it.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from dnp3.web.decode import FrameDecode, TreeNode
from dnp3.web.frames import Direction, RawFrame


class EntryKind(StrEnum):
    """A frame from the wire, or an event such as a connect or a timeout."""

    FRAME = "frame"
    EVENT = "event"


@dataclass(frozen=True)
class LogEntry:
    """One row of the frame log.

    Attributes:
        number: Position in the log, from 1, never reused.
        time: Wall-clock seconds.
        kind: Frame or event.
        direction: TX or RX for a frame; None for an event.
        data: Wire bytes of a frame; empty for an event.
        summary: One line for the list.
        tree: Decode tree of a frame; empty for an event.
        error: True for junk, a bad frame, or a failure event.
    """

    number: int
    time: float
    kind: EntryKind
    direction: Direction | None
    data: bytes
    summary: str
    tree: tuple[TreeNode, ...]
    error: bool


class FrameLog:
    """Ring buffer of log entries with change subscribers."""

    def __init__(self, max_entries: int = 50_000) -> None:
        self._entries: deque[LogEntry] = deque(maxlen=max_entries)
        self._next = 1
        self._last_rx: int | None = None
        self._subscribers: list[Callable[[LogEntry], None]] = []

    @property
    def next_number(self) -> int:
        """The number the next entry gets."""
        return self._next

    @property
    def last_rx_number(self) -> int | None:
        """Number of the latest received frame."""
        return self._last_rx

    def add_frame(self, raw: RawFrame, decode: FrameDecode) -> LogEntry:
        entry = self._append(
            raw.time, EntryKind.FRAME, raw.direction, raw.data, decode.summary, decode.tree, error=raw.frame is None
        )
        if raw.direction is Direction.RX:
            self._last_rx = entry.number
        return entry

    def add_event(self, text: str, time: float, *, error: bool = False) -> LogEntry:
        return self._append(time, EntryKind.EVENT, None, b"", text, (), error=error)

    def entries(self, *, before: int | None = None, limit: int | None = None) -> list[LogEntry]:
        """Entries numbered below `before`, the latest `limit` of them, oldest first."""
        selected = [e for e in self._entries if before is None or e.number < before]
        if limit is not None:
            selected = selected[-limit:] if limit > 0 else []
        return selected

    def get(self, number: int) -> LogEntry | None:
        if not self._entries:
            return None
        offset = number - self._entries[0].number
        if 0 <= offset < len(self._entries):
            return self._entries[offset]
        return None

    def clear(self) -> None:
        self._entries.clear()

    def subscribe(self, callback: Callable[[LogEntry], None]) -> Callable[[], None]:
        """Call `callback` with every new entry; returns a function that stops it."""
        self._subscribers.append(callback)

        def unsubscribe() -> None:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

        return unsubscribe

    def _append(
        self,
        time: float,
        kind: EntryKind,
        direction: Direction | None,
        data: bytes,
        summary: str,
        tree: tuple[TreeNode, ...],
        *,
        error: bool,
    ) -> LogEntry:
        entry = LogEntry(self._next, time, kind, direction, data, summary, tree, error)
        self._next += 1
        self._entries.append(entry)
        for callback in list(self._subscribers):
            callback(entry)
        return entry
