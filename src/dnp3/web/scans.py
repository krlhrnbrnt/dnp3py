"""Run the scan table on a schedule while the link is up.

Scans run one at a time in table order; the master allows one outstanding
request per association anyway (IEEE 1815-2012 4.3). Each connect restarts the
timing, so scans that fell due during an outage are skipped rather than fired
together, and the startup sequence covers the connect-time integrity poll.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace

from dnp3.web.settings import ScanSettings

_MAX_SLEEP = 0.5


@dataclass(frozen=True)
class ScanState:
    """A scan and what the scheduler knows about it.

    Attributes:
        next_due: Monotonic time of the next run; None while disabled or not started.
        last_run: Wall-clock time the last run finished.
        last_result: "ok", or the error text of the last run.
        running: True while the scan is on the wire.
    """

    settings: ScanSettings
    next_due: float | None = None
    last_run: float | None = None
    last_result: str | None = None
    running: bool = False


class ScanScheduler:
    """Decide which scans are due and run them through a callback."""

    def __init__(
        self,
        run: Callable[[ScanSettings], Awaitable[None]],
        on_change: Callable[[list[ScanState]], None],
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._run = run
        self._on_change = on_change
        self._clock = clock
        self._wall_clock = wall_clock
        self._states: dict[str, ScanState] = {}
        self._started = False

    def states(self) -> list[ScanState]:
        return list(self._states.values())

    def set_scans(self, scans: Sequence[ScanSettings]) -> None:
        """Replace the table, keeping the timing of scans whose settings did not change."""
        new: dict[str, ScanState] = {}
        for scan in scans:
            old = self._states.get(scan.id)
            if old is not None and old.settings == scan:
                new[scan.id] = old
            else:
                carried = old if old is not None else ScanState(scan)
                new[scan.id] = replace(carried, settings=scan, next_due=self._due(scan))
        self._states = new
        self._changed()

    def start(self) -> None:
        """Begin timing every enabled scan from now."""
        self._started = True
        self._states = {key: replace(state, next_due=self._due(state.settings)) for key, state in self._states.items()}
        self._changed()

    def stop(self) -> None:
        """Stop timing; nothing is due until the next `start`."""
        self._started = False
        self._states = {key: replace(state, next_due=None, running=False) for key, state in self._states.items()}
        self._changed()

    async def tick(self) -> None:
        """Run every scan that is due now, in table order."""
        now = self._clock()
        due = [s.settings.id for s in self._states.values() if s.next_due is not None and s.next_due <= now]
        for scan_id in due:
            if scan_id in self._states:
                await self._execute(scan_id)

    async def run_now(self, scan_id: str) -> None:
        """Run one scan regardless of its due time.

        Raises:
            KeyError: No scan has that id.
        """
        if scan_id not in self._states:
            raise KeyError(scan_id)
        await self._execute(scan_id)

    async def run_forever(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await self.tick()
            pending = [s.next_due for s in self._states.values() if s.next_due is not None]
            delay = min(pending, default=self._clock() + _MAX_SLEEP) - self._clock()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=min(max(delay, 0.0), _MAX_SLEEP))

    def _due(self, scan: ScanSettings) -> float | None:
        return self._clock() + scan.interval if self._started and scan.enabled else None

    async def _execute(self, scan_id: str) -> None:
        state = self._states[scan_id]
        self._states[scan_id] = replace(state, running=True)
        self._changed()
        try:
            await self._run(state.settings)
            result = "ok"
        except Exception as exc:
            result = str(exc) or type(exc).__name__
        finally:
            # The table may have been edited or the link stopped while the scan ran.
            current = self._states.get(scan_id)
            if current is not None:
                self._states[scan_id] = replace(current, running=False)
        current = self._states.get(scan_id)
        if current is not None:
            self._states[scan_id] = replace(
                current, last_run=self._wall_clock(), last_result=result, next_due=self._due(current.settings)
            )
        self._changed()

    def _changed(self) -> None:
        self._on_change(self.states())
