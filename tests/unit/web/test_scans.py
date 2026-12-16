"""The scan scheduler, driven by a fake clock."""

from __future__ import annotations

import asyncio

import pytest

from dnp3.web.scans import ScanScheduler, ScanState
from dnp3.web.settings import ScanKind, ScanSettings

A = ScanSettings("a", ScanKind.CLASS1, 10.0)
B = ScanSettings("b", ScanKind.CLASS2, 20.0)


class Harness:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.now = 100.0
        self.ran: list[str] = []
        self.changes: list[list[ScanState]] = []
        self.fail = fail or set()
        self.scheduler = ScanScheduler(self.run, self.changes.append, clock=lambda: self.now, wall_clock=lambda: 5000.0)

    async def run(self, scan: ScanSettings) -> None:
        self.ran.append(scan.id)
        if scan.id in self.fail:
            raise RuntimeError(f"{scan.id} failed")


def state(h: Harness, scan_id: str) -> ScanState:
    return next(s for s in h.scheduler.states() if s.settings.id == scan_id)


async def test_nothing_due_right_after_start() -> None:
    h = Harness()
    h.scheduler.set_scans([A, B])
    h.scheduler.start()
    await h.scheduler.tick()
    assert h.ran == []
    assert state(h, "a").next_due == 110.0


async def test_due_after_interval_then_rescheduled() -> None:
    h = Harness()
    h.scheduler.set_scans([A, B])
    h.scheduler.start()
    h.now = 110.0
    await h.scheduler.tick()
    assert h.ran == ["a"]
    a = state(h, "a")
    assert a.next_due == 120.0 and a.last_run == 5000.0 and a.last_result == "ok" and not a.running


async def test_failure_recorded_and_next_scan_still_runs() -> None:
    h = Harness(fail={"a"})
    h.scheduler.set_scans([A, B])
    h.scheduler.start()
    h.now = 125.0
    await h.scheduler.tick()
    assert h.ran == ["a", "b"]
    assert state(h, "a").last_result == "a failed"
    assert state(h, "b").last_result == "ok"


async def test_cancel_propagates() -> None:
    h = Harness()

    async def cancelled(scan: ScanSettings) -> None:
        raise asyncio.CancelledError

    scheduler = ScanScheduler(cancelled, h.changes.append, clock=lambda: h.now)
    scheduler.set_scans([A])
    scheduler.start()
    h.now = 200.0
    with pytest.raises(asyncio.CancelledError):
        await scheduler.tick()


async def test_disabled_scan_never_runs() -> None:
    h = Harness()
    h.scheduler.set_scans([ScanSettings("a", ScanKind.CLASS1, 10.0, enabled=False)])
    h.scheduler.start()
    h.now = 1000.0
    await h.scheduler.tick()
    assert h.ran == [] and state(h, "a").next_due is None


async def test_set_scans_keeps_unchanged_and_resets_edited() -> None:
    h = Harness()
    h.scheduler.set_scans([A, B])
    h.scheduler.start()
    h.now = 110.0
    await h.scheduler.tick()
    h.now = 115.0
    edited = ScanSettings("b", ScanKind.CLASS3, 20.0)
    h.scheduler.set_scans([A, edited])
    assert state(h, "a").next_due == 120.0 and state(h, "a").last_result == "ok"
    assert state(h, "b").next_due == 135.0 and state(h, "b").settings == edited
    h.scheduler.set_scans([edited])
    assert [s.settings.id for s in h.scheduler.states()] == ["b"]


async def test_scans_set_before_start_are_not_due() -> None:
    h = Harness()
    h.scheduler.set_scans([A])
    h.now = 1000.0
    await h.scheduler.tick()
    assert h.ran == [] and state(h, "a").next_due is None


async def test_run_now_runs_and_reschedules() -> None:
    h = Harness()
    h.scheduler.set_scans([A])
    h.scheduler.start()
    h.now = 103.0
    await h.scheduler.run_now("a")
    assert h.ran == ["a"] and state(h, "a").next_due == 113.0
    with pytest.raises(KeyError):
        await h.scheduler.run_now("missing")


async def test_restart_skips_missed_scans() -> None:
    h = Harness()
    h.scheduler.set_scans([A])
    h.scheduler.start()
    h.now = 200.0
    h.scheduler.start()
    await h.scheduler.tick()
    assert h.ran == []


async def test_on_change_called() -> None:
    h = Harness()
    h.scheduler.set_scans([A])
    h.scheduler.start()
    h.now = 110.0
    await h.scheduler.tick()
    assert any(any(s.running for s in change) for change in h.changes)
    assert h.changes[-1][0].last_result == "ok"


async def test_run_forever_stops() -> None:
    ran: list[str] = []

    async def run(scan: ScanSettings) -> None:
        ran.append(scan.id)

    scheduler = ScanScheduler(run, lambda states: None)
    scheduler.set_scans([ScanSettings("fast", ScanKind.CLASS1, 1.0)])
    scheduler.start()
    stop = asyncio.Event()
    task = asyncio.create_task(scheduler.run_forever(stop))
    await asyncio.sleep(1.3)
    stop.set()
    await asyncio.wait_for(task, 2.0)
    assert ran == ["fast"]
