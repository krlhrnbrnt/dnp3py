"""The web master's session against a fake outstation on a simulator channel."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace

import pytest

from dnp3.core.enums import CommandStatus, FunctionCode
from dnp3.core.flags import IIN
from dnp3.master import RequestRejectedError
from dnp3.transport_io.channel import Channel, ChannelError
from dnp3.transport_io.simulator import SimulatorChannel, create_channel_pair
from dnp3.web.framelog import EntryKind, FrameLog
from dnp3.web.frames import Direction
from dnp3.web.points import PointRow, PointType
from dnp3.web.scans import ScanState
from dnp3.web.session import CommandResultRow, ControlRequest, LinkState, Session, SessionError, SessionStatus
from dnp3.web.settings import ConnectionSettings, ScanKind, ScanSettings
from tests.unit.master.test_tcp_runner import (
    MASTER_ADDR,
    OUTSTATION_ADDR,
    FakeOutstation,
    analog_response,
    answer_requests,
    delay_reply,
    echo_reply,
    null_reply,
    unsolicited_response,
)

QUIET = ConnectionSettings(
    master_address=MASTER_ADDR,
    outstation_address=OUTSTATION_ADDR,
    response_timeout=1.0,
    disable_unsolicited_on_startup=False,
    startup_integrity_poll=False,
    enable_unsolicited_on_startup=False,
)

RECONNECT = replace(QUIET, auto_reconnect=True)
BACKOFF = (0.01, 0.04)


class KillableChannel:
    """A simulator end whose reads fail like a reset socket once `kill()` is called."""

    def __init__(self, inner: SimulatorChannel) -> None:
        self.inner = inner
        self.killed = asyncio.Event()

    def kill(self) -> None:
        self.killed.set()

    def __getattr__(self, name: str) -> object:
        return getattr(self.inner, name)

    async def read(self, max_bytes: int) -> bytes:
        read = asyncio.ensure_future(self.inner.read(max_bytes))
        killed = asyncio.ensure_future(self.killed.wait())
        try:
            await asyncio.wait({read, killed}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            # The runner cancels reads it gives up on; an orphaned inner read would swallow the next reply.
            killed.cancel()
            if not read.done():
                read.cancel()
                read.add_done_callback(lambda task: task.cancelled() or task.exception())
        if read.done() and not read.cancelled():
            return read.result()
        raise ChannelError("Read failed: connection reset by peer")


@dataclass
class Rig:
    log: FrameLog = field(default_factory=FrameLog)
    statuses: list[SessionStatus] = field(default_factory=list)
    points: list[PointRow] = field(default_factory=list)
    scans: list[list[ScanState]] = field(default_factory=list)
    commands: list[CommandResultRow] = field(default_factory=list)
    peers: list[FakeOutstation] = field(default_factory=list)
    ends: list[SimulatorChannel] = field(default_factory=list)
    masters: list[KillableChannel] = field(default_factory=list)
    session: Session | None = None
    settings: ConnectionSettings = QUIET

    def factory(self, settings: ConnectionSettings) -> Channel:
        a, b = create_channel_pair()
        self.ends.append(b)
        self.peers.append(FakeOutstation(b))
        self.masters.append(KillableChannel(a))
        return self.masters[-1]  # type: ignore[return-value]

    @property
    def peer(self) -> FakeOutstation:
        return self.peers[-1]

    def make(self, factory: Callable[[ConnectionSettings], Channel] | None = None) -> Session:
        self.session = Session(
            log=self.log,
            on_status=self.statuses.append,
            on_points=self.points.extend,
            on_scans=self.scans.append,
            on_command=self.commands.append,
            channel_factory=factory or self.factory,
            reconnect_backoff=BACKOFF,
        )
        return self.session

    async def connect(self, settings: ConnectionSettings = QUIET, scans: tuple[ScanSettings, ...] = ()) -> Session:
        session = self.session or self.make()
        self.settings = settings
        before = len(self.ends)
        connecting = asyncio.create_task(session.connect(settings, scans))
        while len(self.ends) == before:
            await asyncio.sleep(0)
        await self.ends[-1].open()
        await connecting
        return session


@pytest.fixture
async def rig() -> AsyncIterator[Rig]:
    rig = Rig()
    yield rig
    if rig.session is not None:
        await rig.session.disconnect()


async def test_connect_goes_online_and_logs(rig: Rig) -> None:
    session = await rig.connect()
    assert session.status.state is LinkState.ONLINE
    assert session.status.error is None
    assert any(e.summary.startswith("connected") for e in rig.log.entries())
    assert [s.state for s in rig.statuses][:2] == [LinkState.CONNECTING, LinkState.ONLINE]
    assert session.status.endpoints is not None and session.status.endpoints.transport == "tcp"


async def test_open_failure_stays_offline_with_error(rig: Rig) -> None:
    def broken(settings: ConnectionSettings) -> Channel:
        raise ChannelError("connection refused")

    session = rig.make(broken)
    await session.connect(QUIET, ())
    assert session.status.state is LinkState.OFFLINE
    assert session.status.error is not None and "refused" in session.status.error
    assert rig.log.entries()[-1].error


async def test_connect_twice_refused(rig: Rig) -> None:
    session = await rig.connect()
    with pytest.raises(SessionError):
        await session.connect(QUIET, ())


async def test_rejected_startup_step_stays_online(rig: Rig) -> None:
    session = rig.make()
    settings = ConnectionSettings(
        master_address=MASTER_ADDR,
        outstation_address=OUTSTATION_ADDR,
        response_timeout=1.0,
        disable_unsolicited_on_startup=False,
        startup_integrity_poll=False,
        enable_unsolicited_on_startup=True,
    )
    connecting = asyncio.create_task(session.connect(settings, ()))
    while not rig.ends:
        await asyncio.sleep(0)
    await rig.ends[-1].open()
    answer_requests(rig.peer, 1, {FunctionCode.ENABLE_UNSOLICITED: null_reply(IIN.NO_FUNC_CODE_SUPPORT)})
    await connecting
    assert session.status.state is LinkState.ONLINE
    assert any(e.error and e.kind is EntryKind.EVENT for e in rig.log.entries())


async def test_integrity_poll_fills_points_and_iin(rig: Rig) -> None:
    session = await rig.connect()

    def reply(request: bytes) -> bytes:
        data = bytearray(analog_response(seq=request[0] & 0x0F, fir=True, fin=True, con=False, index=4, value=7.5))
        data[2] |= IIN.DEVICE_RESTART & 0xFF
        return bytes(data)

    responder = answer_requests(rig.peer, 1, {FunctionCode.READ: reply})
    await session.integrity_poll()
    await responder
    assert [(r.type, r.index, r.value) for r in rig.points] == [(PointType.ANALOG_INPUT, 4, 7.5)]
    assert rig.points[0].frame == rig.log.last_rx_number
    assert "DEVICE_RESTART" in session.status.iin


def _analog_reply(index: int) -> Callable[[bytes], bytes]:
    return lambda request: analog_response(seq=request[0] & 0x0F, fir=True, fin=True, con=False, index=index, value=1.0)


async def test_point_left_out_of_an_integrity_poll_goes_stale(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1, {FunctionCode.READ: _analog_reply(5)})
    await session.range_read(30, 0, 5, 5)
    await responder
    responder = answer_requests(rig.peer, 1, {FunctionCode.READ: _analog_reply(4)})
    await session.integrity_poll()
    await responder
    assert [(row.index, row.stale) for row in session.points.rows()] == [(4, False), (5, True)]
    assert rig.points[-1].index == 5 and rig.points[-1].stale


async def test_refused_integrity_poll_marks_nothing_stale(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1, {FunctionCode.READ: _analog_reply(5)})
    await session.range_read(30, 0, 5, 5)
    await responder
    responder = answer_requests(rig.peer, 1, {FunctionCode.READ: null_reply(IIN.OBJECT_UNKNOWN)})
    with pytest.raises(RequestRejectedError):
        await session.integrity_poll()
    await responder
    assert not any(row.stale for row in session.points.rows())


async def test_frames_logged_in_both_directions(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1)
    await session.class_poll(True, False, False)
    await responder
    frames = [e for e in rig.log.entries() if e.kind is EntryKind.FRAME]
    assert {e.direction for e in frames} == {Direction.TX, Direction.RX}
    assert any(e.summary.startswith("READ") for e in frames)


async def test_range_read_and_utility_actions(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 4)
    await session.range_read(30, 1, 0, 9)
    await session.enable_unsolicited()
    await session.disable_unsolicited()
    await session.clear_restart()
    requests = await responder
    assert [FunctionCode(r[1]) for r in requests] == [
        FunctionCode.READ,
        FunctionCode.ENABLE_UNSOLICITED,
        FunctionCode.DISABLE_UNSOLICITED,
        FunctionCode.WRITE,
    ]


async def test_time_sync(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 2)
    await session.time_sync()
    requests = await responder
    assert FunctionCode(requests[-1][1]) is FunctionCode.WRITE


@pytest.mark.parametrize(
    ("method", "function", "text"),
    [
        ("cold_restart", FunctionCode.COLD_RESTART, "cold restart accepted: outstation back in 2.5 s"),
        ("warm_restart", FunctionCode.WARM_RESTART, "warm restart accepted: outstation back in 2.5 s"),
    ],
)
async def test_restart_reports_the_announced_time(rig: Rig, method: str, function: FunctionCode, text: str) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1, {function: delay_reply(2500)})
    assert await getattr(session, method)() == text
    [request] = await responder
    assert FunctionCode(request[1]) is function
    assert any(e.summary == text and not e.error for e in rig.log.entries())


async def test_delay_measure_reports_the_delays(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1, {FunctionCode.DELAY_MEASURE: delay_reply(40)})
    text = await session.delay_measure()
    await responder
    assert text.startswith("delay measure: round trip ") and "outstation turnaround 40 ms" in text
    assert "one-way delay" in text
    assert any(e.summary == text for e in rig.log.entries())


async def test_refused_restart_is_logged_and_raised(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1)
    with pytest.raises(Exception, match="g52"):
        await session.cold_restart()
    await responder
    assert session.status.state is LinkState.ONLINE
    assert any(e.error and "cold restart failed" in e.summary for e in rig.log.entries())


async def test_direct_operate_result_row(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1, {FunctionCode.DIRECT_OPERATE: echo_reply(CommandStatus.SUCCESS)})
    row = await session.operate(ControlRequest(kind="crob", index=3, mode="direct", code="trip"))
    await responder
    assert row.points == ((3, "SUCCESS", "SUCCESS"),) and row.error is None
    assert rig.commands == [row]


async def test_select_before_operate_analog(rig: Rig) -> None:
    session = await rig.connect()
    echo = echo_reply(CommandStatus.SUCCESS)
    responder = answer_requests(rig.peer, 2, {FunctionCode.SELECT: echo, FunctionCode.OPERATE: echo})
    row = await session.operate(ControlRequest(kind="analog", index=2, mode="sbo", value=12.0))
    requests = await responder
    assert [FunctionCode(r[1]) for r in requests] == [FunctionCode.SELECT, FunctionCode.OPERATE]
    assert row.points[0][0] == 2


async def test_octet_string_write_then_read_back(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 2)
    row = await session.operate(ControlRequest(kind="octet_string", index=3, mode="direct", text="MyStation"))
    requests = await responder
    assert [FunctionCode(r[1]) for r in requests] == [FunctionCode.WRITE, FunctionCode.READ]
    assert b"MyStation" in requests[0]
    assert requests[1][2:4] == bytes([110, 0])  # g110v0
    assert row.points == ((3, "SUCCESS", "SUCCESS"),) and row.error is None
    assert rig.commands == [row]


async def test_operate_records_its_frames_and_outstation(rig: Rig) -> None:
    session = await rig.connect()
    first = rig.log.next_number
    responder = answer_requests(rig.peer, 1, {FunctionCode.DIRECT_OPERATE: echo_reply(CommandStatus.SUCCESS)})
    row = await session.operate(ControlRequest(kind="crob", index=3, mode="direct", code="trip"))
    await responder
    assert row.frames == (first, rig.log.next_number - 1)
    assert row.frames[1] > row.frames[0]
    assert row.outstation == f"{rig.settings.host}:{rig.settings.port}/{rig.settings.outstation_address}"


async def test_octet_string_frames_stop_before_the_read_back(rig: Rig) -> None:
    # The WRITE and its response only; the read-back READ comes after the range.
    session = await rig.connect()
    first = rig.log.next_number
    responder = answer_requests(rig.peer, 2)
    row = await session.operate(ControlRequest(kind="octet_string", index=3, mode="direct", text="MyStation"))
    await responder
    assert row.frames is not None
    assert row.frames[0] == first and row.frames[1] > row.frames[0]
    assert row.frames[1] < rig.log.next_number - 1


async def test_control_while_offline_has_no_frames(rig: Rig) -> None:
    session = rig.make()
    with pytest.raises(SessionError):
        await session.operate(ControlRequest(kind="crob", index=3, mode="direct", code="trip"))
    assert rig.commands[0].frames is None and rig.commands[0].outstation == ""


async def test_rejected_octet_string_write_reports_error_and_skips_read(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1, {FunctionCode.WRITE: null_reply(IIN.PARAMETER_ERROR)})
    with pytest.raises(RequestRejectedError):
        await session.operate(ControlRequest(kind="octet_string", index=3, mode="direct", text="x"))
    await responder
    assert len(rig.commands) == 1 and rig.commands[0].error


async def test_octet_string_read_back_timeout_keeps_success_row(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1)  # answers the WRITE only
    with pytest.raises(Exception, match=r"(?i)timeout|response"):
        await session.operate(ControlRequest(kind="octet_string", index=3, mode="direct", text="x"))
    await responder
    assert [row.error for row in rig.commands] == [None]


async def test_failed_operate_emits_error_row(rig: Rig) -> None:
    session = await rig.connect()
    with pytest.raises(Exception, match=r"(?i)timeout|response"):
        await session.operate(ControlRequest(kind="crob", index=1, mode="direct", code="pulse_on"))
    assert rig.commands[-1].error


async def test_link_drop_goes_offline_and_waiting_control_fails(rig: Rig) -> None:
    session = await rig.connect()
    poll = asyncio.create_task(session.integrity_poll())
    await rig.peer.read_fragments(1)
    operate = asyncio.create_task(session.operate(ControlRequest(kind="crob", index=1, mode="direct")))
    await asyncio.sleep(0.05)
    rig.masters[-1].kill()
    results = await asyncio.gather(poll, operate, return_exceptions=True)
    assert all(isinstance(r, Exception) for r in results)
    assert session.status.state is LinkState.OFFLINE and session.status.error
    assert any(e.summary.startswith("link lost") for e in rig.log.entries())
    assert not any("DIRECT_OPERATE" in e.summary for e in rig.log.entries())
    assert session.stats.snapshot().link_drops == 1

    await rig.connect()
    responder = answer_requests(rig.peer, 1)
    await session.class_poll(True, True, True)
    [request] = await responder
    assert FunctionCode(request[1]) is FunctionCode.READ


async def test_unsolicited_while_idle_updates_points_and_is_confirmed(rig: Rig) -> None:
    await rig.connect()
    await rig.peer.send_fragment(unsolicited_response(seq=0, index=9, value=1.5))
    [confirm] = await rig.peer.read_fragments(1)
    assert FunctionCode(confirm[1]) is FunctionCode.CONFIRM
    assert [(r.index, r.source) for r in rig.points] == [(9, "unsolicited")]


async def test_actions_refused_when_offline(rig: Rig) -> None:
    session = rig.make()
    with pytest.raises(SessionError):
        await session.integrity_poll()
    with pytest.raises(SessionError):
        await session.operate(ControlRequest(kind="crob", index=1, mode="direct"))


async def test_disconnect_then_connect_again(rig: Rig) -> None:
    session = await rig.connect()
    await session.disconnect()
    assert session.status.state is LinkState.OFFLINE and session.status.error is None
    assert rig.log.entries()[-1].summary == "disconnected"
    await rig.connect()
    assert session.status.state is LinkState.ONLINE


async def test_scan_runs_while_connected_and_stops_on_disconnect(rig: Rig) -> None:
    scan = ScanSettings("fast", ScanKind.CLASS1, 1.0)
    session = await rig.connect(scans=(scan,))
    responder = answer_requests(rig.peer, 1)
    [request] = await asyncio.wait_for(responder, 3.0)
    assert FunctionCode(request[1]) is FunctionCode.READ
    await session.disconnect()
    assert all(s.next_due is None for s in session.scheduler.states())


async def test_set_scans_and_run_now(rig: Rig) -> None:
    session = await rig.connect()
    session.set_scans([ScanSettings("r", ScanKind.RANGE, 60.0, group=1, variation=2, start=0, stop=3)])
    responder = answer_requests(rig.peer, 1)
    await session.run_scan_now("r")
    [request] = await responder
    assert FunctionCode(request[1]) is FunctionCode.READ
    assert session.scheduler.states()[0].last_result == "ok"


class SlowOpen:
    """A channel whose open waits until released, like a TCP dial to an unreachable host."""

    def __init__(self, inner: Channel) -> None:
        self.inner = inner
        self.release = asyncio.Event()
        self.closed = False

    def __getattr__(self, name: str) -> object:
        return getattr(self.inner, name)

    async def open(self) -> None:
        await self.release.wait()
        await self.inner.open()

    async def close(self) -> None:
        self.closed = True
        await self.inner.close()


async def test_disconnect_while_connecting_cancels_the_attempt(rig: Rig) -> None:
    slow: list[SlowOpen] = []

    def factory(settings: ConnectionSettings) -> Channel:
        slow.append(SlowOpen(rig.factory(settings)))
        return slow[-1]  # type: ignore[return-value]

    session = rig.make(factory)
    first = asyncio.create_task(session.connect(QUIET, ()))
    while not slow:
        await asyncio.sleep(0)
    assert session.status.state is LinkState.CONNECTING
    await session.disconnect()
    assert session.status.state is LinkState.OFFLINE
    await asyncio.wait_for(first, 1.0)
    assert slow[0].closed

    second = asyncio.create_task(session.connect(QUIET, ()))
    while len(slow) < 2:
        await asyncio.sleep(0)
    slow[1].release.set()
    await rig.ends[-1].open()
    await second
    slow[0].release.set()
    await asyncio.sleep(0.05)
    assert session.status.state is LinkState.ONLINE
    responder = answer_requests(rig.peer, 1)
    await session.class_poll(True, True, True)
    await responder


async def test_unexpected_open_error_goes_offline(rig: Rig) -> None:
    def broken(settings: ConnectionSettings) -> Channel:
        raise UnicodeError("label too long")

    session = rig.make(broken)
    await session.connect(QUIET, ())
    assert session.status.state is LinkState.OFFLINE and "label too long" in (session.status.error or "")


async def test_refused_startup_step_does_not_skip_the_rest(rig: Rig) -> None:
    session = rig.make()
    settings = ConnectionSettings(
        master_address=MASTER_ADDR,
        outstation_address=OUTSTATION_ADDR,
        response_timeout=1.0,
        disable_unsolicited_on_startup=True,
        startup_integrity_poll=True,
        enable_unsolicited_on_startup=False,
    )
    connecting = asyncio.create_task(session.connect(settings, ()))
    while not rig.ends:
        await asyncio.sleep(0)
    await rig.ends[-1].open()
    responder = answer_requests(rig.peer, 2, {FunctionCode.DISABLE_UNSOLICITED: null_reply(IIN.NO_FUNC_CODE_SUPPORT)})
    await connecting
    requests = await responder
    assert [FunctionCode(r[1]) for r in requests] == [FunctionCode.DISABLE_UNSOLICITED, FunctionCode.READ]
    assert session.status.state is LinkState.ONLINE
    assert any("disable unsolicited" in e.summary and e.error for e in rig.log.entries())


async def test_new_connection_clears_points(rig: Rig) -> None:
    cleared: list[bool] = []
    session = rig.make()
    session.on_points_cleared = lambda: cleared.append(True)
    await rig.connect()

    def reply(request: bytes) -> bytes:
        return analog_response(seq=request[0] & 0x0F, fir=True, fin=True, con=False, index=4, value=7.5)

    responder = answer_requests(rig.peer, 1, {FunctionCode.READ: reply})
    await session.integrity_poll()
    await responder
    assert session.points.rows()
    await session.disconnect()
    await rig.connect()
    assert session.points.rows() == [] and cleared == [True, True]


async def test_protocol_fault_stays_online(rig: Rig) -> None:
    session = await rig.connect()

    def two_fragments(request: bytes) -> bytes:
        # A control answer must fit one fragment; FIN clear breaks that rule.
        return analog_response(seq=request[0] & 0x0F, fir=True, fin=False, con=True, index=0, value=0.0)

    answer_requests(rig.peer, 1, {FunctionCode.DIRECT_OPERATE: two_fragments})
    with pytest.raises(Exception):  # noqa: B017 - any runner error; the point is the state after it
        await session.operate(ControlRequest(kind="crob", index=1, mode="direct"))
    assert session.status.state is LinkState.ONLINE
    assert not any(e.summary.startswith("link lost") for e in rig.log.entries())

    async def answer_read() -> None:
        while True:
            [request] = await rig.peer.read_fragments(1)
            if FunctionCode(request[1]) is FunctionCode.READ:
                await rig.peer.send_fragment(null_reply()(request))
                return

    responder = asyncio.create_task(answer_read())
    await session.class_poll(True, False, False)
    await responder


async def test_refused_read_is_reported(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1, {FunctionCode.READ: null_reply(IIN.OBJECT_UNKNOWN)})
    with pytest.raises(RequestRejectedError):
        await session.range_read(99, 1, 0, 3)
    await responder
    assert session.status.state is LinkState.ONLINE
    assert any("OBJECT_UNKNOWN" in e.summary and e.error for e in rig.log.entries())


async def test_stats_count_connects_and_exchanges(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1)
    await session.class_poll(True, False, False)
    await responder
    stats = session.stats.snapshot()
    assert stats.connects == 1
    assert (stats.requests, stats.responses) == (1, 1)
    assert stats.frames_sent >= 1 and stats.response_ms_last is not None


async def test_stats_count_timeouts(rig: Rig) -> None:
    session = await rig.connect(replace(QUIET, response_timeout=0.2))
    with pytest.raises(Exception, match=r"(?i)timeout|response"):
        await session.class_poll(True, False, False)
    assert session.stats.snapshot().timeouts == 1


async def test_stats_survive_a_new_connection(rig: Rig) -> None:
    session = await rig.connect()
    await session.disconnect()
    await rig.connect()
    assert session.stats.snapshot().connects == 2


async def open_next_end(rig: Rig, count: int) -> None:
    """Wait for the session to ask for channel number `count`, then open its far end."""
    while len(rig.ends) < count:
        await asyncio.sleep(0)
    await rig.ends[count - 1].open()


async def until_state(session: Session, state: LinkState) -> None:
    while session.status.state is not state:
        await asyncio.sleep(0.005)


async def test_dropped_link_stays_offline_without_auto_reconnect(rig: Rig) -> None:
    session = await rig.connect()
    rig.masters[-1].kill()
    await until_state(session, LinkState.OFFLINE)
    await asyncio.sleep(0.1)
    assert len(rig.ends) == 1
    assert session.status.retry_at is None


async def test_auto_reconnect_after_a_dropped_link_keeps_the_points(rig: Rig) -> None:
    cleared: list[bool] = []
    session = rig.make()
    session.on_points_cleared = lambda: cleared.append(True)
    await rig.connect(RECONNECT)
    responder = answer_requests(rig.peer, 1, {FunctionCode.READ: _analog_reply(4)})
    await session.integrity_poll()
    await responder
    rig.masters[-1].kill()
    await open_next_end(rig, 2)
    await until_state(session, LinkState.ONLINE)
    assert [row.index for row in session.points.rows()] == [4]
    assert cleared == [True]
    assert session.status.retry_at is None and session.status.error is None
    assert any(e.summary.startswith("reconnecting in") for e in rig.log.entries())
    assert session.stats.snapshot().connects == 2
    responder = answer_requests(rig.peer, 1)
    await session.class_poll(True, False, False)
    await responder


async def test_failed_opens_are_retried_with_growing_delays(rig: Rig) -> None:
    attempts: list[float] = []

    def refuse_twice(settings: ConnectionSettings) -> Channel:
        attempts.append(asyncio.get_running_loop().time())
        if len(attempts) <= 2:
            raise ChannelError("connection refused")
        return rig.factory(settings)

    session = rig.make(refuse_twice)
    await session.connect(RECONNECT, ())
    assert session.status.state is LinkState.OFFLINE and session.status.retry_at is not None
    assert "refused" in (session.status.error or "")
    await open_next_end(rig, 1)
    await until_state(session, LinkState.ONLINE)
    assert len(attempts) == 3
    first, second = attempts[1] - attempts[0], attempts[2] - attempts[1]
    assert first >= BACKOFF[0] and second >= 2 * BACKOFF[0]
    retries = [s.retry_at for s in rig.statuses if s.retry_at is not None]
    assert len(retries) == 2


async def test_backoff_stops_growing_at_its_maximum(rig: Rig) -> None:
    def broken(settings: ConnectionSettings) -> Channel:
        raise ChannelError("connection refused")

    session = rig.make(broken)
    await session.connect(RECONNECT, ())
    for _ in range(4):
        retry_at = session.status.retry_at
        assert retry_at is not None
        while session.status.retry_at in (retry_at, None):
            await asyncio.sleep(0.002)
    texts = [e.summary.removeprefix("reconnecting in ") for e in rig.log.entries() if "reconnecting" in e.summary]
    assert texts[:4] == ["0.01 s", "0.02 s", "0.04 s", "0.04 s"]


async def test_disconnect_stops_the_retries(rig: Rig) -> None:
    calls: list[int] = []

    def broken(settings: ConnectionSettings) -> Channel:
        calls.append(1)
        raise ChannelError("connection refused")

    session = rig.make(broken)
    await session.connect(RECONNECT, ())
    assert session.status.retry_at is not None
    await session.disconnect()
    assert session.status.state is LinkState.OFFLINE and session.status.retry_at is None
    count = len(calls)
    await asyncio.sleep(0.1)
    assert len(calls) == count
    assert rig.log.entries()[-1].summary == "reconnect stopped"


async def test_connect_while_waiting_to_retry_replaces_the_retry(rig: Rig) -> None:
    refuse = [True]

    def factory(settings: ConnectionSettings) -> Channel:
        if refuse[0]:
            raise ChannelError("connection refused")
        return rig.factory(settings)

    session = rig.make(factory)
    await session.connect(RECONNECT, ())
    assert session.status.retry_at is not None
    refuse[0] = False
    connecting = asyncio.create_task(session.connect(QUIET, ()))
    await open_next_end(rig, 1)
    await connecting
    assert session.status.state is LinkState.ONLINE and session.status.retry_at is None
    await asyncio.sleep(0.1)
    assert len(rig.ends) == 1
