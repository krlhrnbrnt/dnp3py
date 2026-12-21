"""One outstation session: connect, startup, reads, controls, scans, teardown.

The session sends only what the user scheduled or clicked. The master's
automatic IIN reactions (clear restart, integrity poll on event overflow, time
sync on NEED_TIME) are switched off: on a test bench the IIN bits are findings
to show, not requests to answer. The page shows them as badges and offers the
matching buttons.

A dropped link takes the session offline. It stays there until the user
connects again or, with auto reconnect on, until a retry gets the link back.
Requests waiting for the runner fail either way instead of going out on a
later connection: a control sent minutes after the click is worse than one
that fails.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, TypeVar

from dnp3.core.enums import ControlCode
from dnp3.core.flags import IIN
from dnp3.master import (
    AnalogOutputVariation,
    CommandTaskResult,
    LinkError,
    Master,
    MasterConfig,
    MasterRunner,
    MasterRunnerError,
    RequestRejectedError,
    ResponseTimeoutError,
)
from dnp3.master.handler import ResponseInfo
from dnp3.transport_io.channel import Channel, ChannelError, TcpConfig
from dnp3.transport_io.tcp_client import TcpClientChannel
from dnp3.transport_io.udp import UdpChannel, UdpConfig
from dnp3.web.decode import FragmentDecoder
from dnp3.web.export import Endpoints
from dnp3.web.framelog import FrameLog
from dnp3.web.frames import Direction, RawFrame, TapChannel
from dnp3.web.points import PointRow, PointStore
from dnp3.web.scans import ScanScheduler, ScanState
from dnp3.web.settings import ConnectionSettings, ScanKind, ScanSettings, Transport
from dnp3.web.stats import StatsCollector

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

_LISTEN_TIMEOUT = 1.0
# Seconds before the first automatic retry, doubling after each failed one up to the
# second figure. opendnp3's ChannelRetry defaults to the same 1 s and 1 min.
DEFAULT_RECONNECT_BACKOFF = (1.0, 60.0)
# IIN2 bits an outstation sets when it did not carry out a request (IEEE 1815-2012 4.2.2.7.2).
_REFUSED = IIN.NO_FUNC_CODE_SUPPORT | IIN.OBJECT_UNKNOWN | IIN.PARAMETER_ERROR
_CROB_CODES = {
    "latch_on": ControlCode.LATCH_ON,
    "latch_off": ControlCode.LATCH_OFF,
    "pulse_on": ControlCode.PULSE_ON,
    "pulse_off": ControlCode.PULSE_OFF,
    "trip": ControlCode.TRIP_PULSE_ON,
    "close": ControlCode.CLOSE_PULSE_ON,
}


class LinkState(StrEnum):
    OFFLINE = "offline"
    CONNECTING = "connecting"
    ONLINE = "online"


@dataclass(frozen=True)
class SessionStatus:
    """What the top bar shows.

    Attributes:
        error: Why the link went offline or failed to open; None after a clean disconnect.
        iin: Names of the IIN bits set in the latest response.
        endpoints: Addresses of the live or last link.
        retry_at: When the next automatic connect starts, on the `time.monotonic()` clock; None if none is due.
    """

    state: LinkState
    error: str | None = None
    iin: tuple[str, ...] = ()
    endpoints: Endpoints | None = None
    retry_at: float | None = None


@dataclass(frozen=True)
class ControlRequest:
    """A control from the page: a CROB, an analog output value, or an octet string to WRITE.

    An octet string is written, not operated, so `mode` does not apply to it.
    """

    kind: Literal["crob", "analog", "octet_string"]
    index: int
    mode: Literal["direct", "sbo"]
    code: Literal["latch_on", "latch_off", "pulse_on", "pulse_off", "trip", "close"] = "latch_on"
    on_time: int = 1000
    off_time: int = 1000
    count: int = 1
    value: float = 0.0
    variation: AnalogOutputVariation = AnalogOutputVariation.INT32
    text: str = ""


@dataclass(frozen=True)
class CommandResultRow:
    """Outcome of one control: per point (index, `CommandPointState` name, `CommandStatus` name), or an error.

    An accepted octet string write reports its one point with state and status SUCCESS.

    `outstation` is `host:port/address` of the settings the session last opened, empty if it never opened one.
    `frames` is the first and last frame log entry numbers added while the control ran, None if none were added.
    """

    time: float
    request: ControlRequest
    points: tuple[tuple[int, str, str], ...]
    error: str | None = None
    outstation: str = ""
    frames: tuple[int, int] | None = None


class SessionError(Exception):
    """The session refused an action: not connected, or already connected."""


ChannelFactory = Callable[[ConnectionSettings], Channel]


def default_channel(settings: ConnectionSettings) -> Channel:
    """A TCP client or UDP channel to the configured outstation."""
    if settings.transport is Transport.UDP:
        return UdpChannel(
            UdpConfig(remote_host=settings.host, remote_port=settings.port, local_port=settings.udp_local_port)
        )
    return TcpClientChannel(config=TcpConfig(host=settings.host, port=settings.port))


def _seconds(milliseconds: int) -> str:
    return f"{milliseconds / 1000:g} s"


def _describe(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


async def _close_quietly(runner: MasterRunner | None, tap: TapChannel | None) -> None:
    if runner is not None:
        with contextlib.suppress(Exception):
            await runner.close()
    if tap is not None:
        with contextlib.suppress(Exception):
            await tap.close()


class Session:
    """Owns the master runner for one outstation at a time."""

    def __init__(
        self,
        *,
        log: FrameLog,
        on_status: Callable[[SessionStatus], None],
        on_points: Callable[[list[PointRow]], None],
        on_scans: Callable[[list[ScanState]], None],
        on_command: Callable[[CommandResultRow], None],
        channel_factory: ChannelFactory = default_channel,
        reconnect_backoff: tuple[float, float] = DEFAULT_RECONNECT_BACKOFF,
    ) -> None:
        self._log = log
        self._on_status = on_status
        self._on_command = on_command
        self._channel_factory = channel_factory
        self._status = SessionStatus(LinkState.OFFLINE)
        self._points = PointStore(on_points, lambda: log.last_rx_number)
        self._scheduler = ScanScheduler(self._run_scan, on_scans)
        self._decoders = {d: FragmentDecoder(d) for d in Direction}
        self._stats = StatsCollector()
        self._runner: MasterRunner | None = None
        self._tap: TapChannel | None = None
        self._settings: ConnectionSettings | None = None
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []
        self._generation = 0
        self._connect_task: asyncio.Task[object] | None = None
        self._backoff = reconnect_backoff
        self._next_delay = reconnect_backoff[0]
        self._retry: asyncio.Task[None] | None = None
        # asyncio keeps only weak references to tasks; these hold the retries until they finish.
        self._retries: set[asyncio.Task[None]] = set()
        # Called when a new connection empties the point tables.
        self.on_points_cleared: Callable[[], None] = lambda: None

    @property
    def status(self) -> SessionStatus:
        return self._status

    @property
    def points(self) -> PointStore:
        return self._points

    @property
    def stats(self) -> StatsCollector:
        """Counts across connections, until reset."""
        return self._stats

    @property
    def scheduler(self) -> ScanScheduler:
        return self._scheduler

    # -- lifecycle ------------------------------------------------------------

    async def connect(self, connection: ConnectionSettings, scans: Sequence[ScanSettings]) -> None:
        """Open the link and run the startup steps. A failure to open leaves the session offline with the error.

        A connect from the user empties the point tables, since it may reach another outstation,
        and replaces any automatic retry that was waiting.
        """
        if self._status.state is not LinkState.OFFLINE:
            raise SessionError(f"already {self._status.state.value}")
        self._cancel_retry()
        self._next_delay = self._backoff[0]
        self._points.clear()
        self.on_points_cleared()
        await self._open(connection, scans)

    async def _open(self, connection: ConnectionSettings, scans: Sequence[ScanSettings]) -> None:
        """One connect attempt. With auto reconnect on, a failed attempt schedules the next.

        A `disconnect()` while the link is opening cancels this attempt. Each attempt carries a
        generation number, so an attempt that finishes after it was superseded closes only its own
        runner and channel and never touches the current session.
        """
        self._generation += 1
        generation = self._generation
        self._connect_task = asyncio.current_task()
        self._settings = connection
        self._set_status(state=LinkState.CONNECTING, error=None, iin=(), endpoints=None, retry_at=None)
        for decoder in self._decoders.values():
            decoder.reset()
        runner: MasterRunner | None = None
        tap: TapChannel | None = None
        try:
            tap = TapChannel(self._channel_factory(connection), self._record)
            runner = MasterRunner(
                master=Master(handler=self._points, config=self._master_config(connection)),
                channel=tap,
                response_timeout=connection.response_timeout,
            )
            await runner.open()
        except asyncio.CancelledError:
            await _close_quietly(runner, tap)
            if generation != self._generation:
                return
            raise
        except Exception as exc:
            await _close_quietly(runner, tap)
            if generation == self._generation:
                self._event(f"connect to {connection.host}:{connection.port} failed: {_describe(exc)}", error=True)
                retry_at = self._schedule_retry() if connection.auto_reconnect else None
                self._set_status(state=LinkState.OFFLINE, error=_describe(exc), retry_at=retry_at)
            return
        finally:
            if self._connect_task is asyncio.current_task():
                self._connect_task = None
        if generation != self._generation:
            await _close_quietly(runner, tap)
            return
        self._runner, self._tap = runner, tap
        self._stop = asyncio.Event()
        self._next_delay = self._backoff[0]
        self._set_status(state=LinkState.ONLINE, endpoints=self._endpoints(connection, tap))
        self._stats.connected()
        self._event(f"connected to {connection.host}:{connection.port} over {connection.transport.value.upper()}")
        if not await self._startup(runner, connection) or generation != self._generation:
            return
        self._scheduler.set_scans(scans)
        self._scheduler.start()
        self._tasks = [
            asyncio.create_task(self._scheduler.run_forever(self._stop)),
            asyncio.create_task(self._listen()),
        ]

    async def _startup(self, runner: MasterRunner, connection: ConnectionSettings) -> bool:
        """Run the enabled startup steps one by one; returns False if the link went away.

        `MasterRunner.startup()` stops at the first failure. Here a refused step is logged and the
        next one still runs, as opendnp3's independent startup tasks do: an outstation without
        unsolicited reporting refuses DISABLE_UNSOLICITED, and its integrity poll still matters.
        """
        steps: list[tuple[str, Callable[[MasterRunner], Awaitable[object]]]] = []
        if connection.disable_unsolicited_on_startup:
            steps.append(("disable unsolicited", lambda r: r.disable_unsolicited()))
        if connection.time_sync_on_startup:
            steps.append(("time sync", lambda r: r.time_sync()))
        if connection.startup_integrity_poll:
            steps.append(("integrity poll", lambda r: r.integrity_poll()))
        if connection.enable_unsolicited_on_startup:
            steps.append(("enable unsolicited", lambda r: r.enable_unsolicited()))
        for label, step in steps:
            try:
                await self._call(f"startup {label}", step)
            except Exception:  # _call has logged it, or dropped the link
                if runner is not self._runner or self._status.state is not LinkState.ONLINE:
                    return False
        return runner is self._runner and self._status.state is LinkState.ONLINE

    async def disconnect(self) -> None:
        """Close the link at the user's request, also while it is still opening, and stop any retries."""
        self._generation += 1
        if self._status.state is LinkState.OFFLINE:
            if self._cancel_retry():
                self._event("reconnect stopped")
                self._set_status(retry_at=None)
            return
        attempt = self._connect_task
        if attempt is not None and attempt is not asyncio.current_task():
            attempt.cancel()
        await self._teardown()
        self._event("disconnected")
        self._set_status(state=LinkState.OFFLINE, error=None)

    # -- actions --------------------------------------------------------------

    async def integrity_poll(self) -> None:
        poll = self._points.begin_integrity()
        completed = False
        try:
            await self._call("integrity poll", lambda r: r.integrity_poll())
            completed = True
        finally:
            self._points.end_integrity(poll, completed=completed)

    async def class_poll(self, class_1: bool, class_2: bool, class_3: bool) -> None:
        await self._call("class poll", lambda r: r.class_poll(class_1=class_1, class_2=class_2, class_3=class_3))

    async def range_read(self, group: int, variation: int, start: int, stop: int) -> None:
        await self._call(
            f"read g{group}v{variation} [{start}-{stop}]",
            lambda r: r.request(r.master.build_range_poll(group, variation, start, stop)),
        )

    async def enable_unsolicited(self) -> None:
        await self._call("enable unsolicited", lambda r: r.enable_unsolicited())

    async def disable_unsolicited(self) -> None:
        await self._call("disable unsolicited", lambda r: r.disable_unsolicited())

    async def time_sync(self) -> None:
        await self._call("time sync", lambda r: r.time_sync())

    async def clear_restart(self) -> None:
        await self._call("clear restart", lambda r: r.clear_restart())

    async def cold_restart(self) -> str:
        """Send COLD_RESTART; returns and logs the restart time the outstation announced."""
        delay_ms = await self._call("cold restart", lambda r: r.cold_restart())
        return self._result(f"cold restart accepted: outstation back in {_seconds(delay_ms)}")

    async def warm_restart(self) -> str:
        """Send WARM_RESTART; returns and logs the restart time the outstation announced."""
        delay_ms = await self._call("warm restart", lambda r: r.warm_restart())
        return self._result(f"warm restart accepted: outstation back in {_seconds(delay_ms)}")

    async def delay_measure(self) -> str:
        """Send DELAY_MEASURE; returns and logs the measured delays."""
        measured = await self._call("delay measure", lambda r: r.delay_measure())
        return self._result(
            f"delay measure: round trip {measured.round_trip_ms} ms, "
            f"outstation turnaround {measured.outstation_delay_ms} ms, "
            f"one-way delay {measured.one_way_delay_ms} ms"
        )

    def _result(self, text: str) -> str:
        self._event(text)
        return text

    async def operate(self, request: ControlRequest) -> CommandResultRow:
        """Send one control and report each point's result."""
        if request.kind == "octet_string":
            return await self._write_octet_string(request)
        builder = Master.command_builder(self._runner.master) if self._runner is not None else None
        first = self._log.next_number
        try:
            if builder is None:
                raise SessionError("not connected")
            if request.kind == "crob":
                builder.add_crob(
                    request.index,
                    _CROB_CODES[request.code],
                    count=request.count,
                    on_time=request.on_time,
                    off_time=request.off_time,
                )
            else:
                builder.add_analog(request.index, request.value, variation=request.variation)
            if request.mode == "direct":
                direct = builder.build_direct_operate()
                result = await self._call("direct operate", lambda r: r.direct_operate(direct))
            else:
                select = builder.build_select()
                result = await self._call("select-before-operate", lambda r: r.select_and_operate(select))
        except Exception as exc:
            row = CommandResultRow(
                time.time(),
                request,
                (),
                error=_describe(exc),
                outstation=self._outstation(),
                frames=self._frames(first),
            )
            self._on_command(row)
            raise
        row = CommandResultRow(
            time.time(),
            request,
            self._point_results(result),
            outstation=self._outstation(),
            frames=self._frames(first),
        )
        self._on_command(row)
        return row

    async def _write_octet_string(self, request: ControlRequest) -> CommandResultRow:
        index = request.index
        data = request.text.encode("ascii")
        first = self._log.next_number
        try:
            await self._call(f"write g110v{len(data)} index {index}", lambda r: r.write_octet_string(index, data))
        except Exception as exc:
            error_row = CommandResultRow(
                time.time(),
                request,
                (),
                error=_describe(exc),
                outstation=self._outstation(),
                frames=self._frames(first),
            )
            self._on_command(error_row)
            raise
        row = CommandResultRow(
            time.time(),
            request,
            ((index, "SUCCESS", "SUCCESS"),),
            outstation=self._outstation(),
            frames=self._frames(first),
        )
        self._on_command(row)
        # A WRITE response carries no value, so read back what the outstation stored.
        # A failed read-back does not undo the write; it is reported as its own error.
        await self.range_read(110, 0, index, index)
        return row

    def _outstation(self) -> str:
        settings = self._settings
        return "" if settings is None else f"{settings.host}:{settings.port}/{settings.outstation_address}"

    def _frames(self, first: int) -> tuple[int, int] | None:
        after = self._log.next_number
        return (first, after - 1) if after > first else None

    def set_scans(self, scans: Sequence[ScanSettings]) -> None:
        self._scheduler.set_scans(scans)

    async def run_scan_now(self, scan_id: str) -> None:
        self._require_online()
        await self._scheduler.run_now(scan_id)

    # -- internals ------------------------------------------------------------

    @staticmethod
    def _master_config(connection: ConnectionSettings) -> MasterConfig:
        return MasterConfig(
            address=connection.master_address,
            outstation_address=connection.outstation_address,
            response_timeout=connection.response_timeout,
            disable_unsolicited_on_startup=connection.disable_unsolicited_on_startup,
            time_sync_on_startup=connection.time_sync_on_startup,
            startup_integrity_poll=connection.startup_integrity_poll,
            enable_unsolicited_on_startup=connection.enable_unsolicited_on_startup,
            react_to_restart=False,
            integrity_on_event_overflow=False,
            time_sync_on_need_time=False,
        )

    @staticmethod
    def _endpoints(connection: ConnectionSettings, tap: TapChannel) -> Endpoints:
        local = tap.local_address or ("unknown", 0)
        remote = tap.remote_address or (connection.host, connection.port)
        transport: Literal["tcp", "udp"] = "udp" if connection.transport is Transport.UDP else "tcp"
        return Endpoints(transport, (str(local[0]), int(local[1])), (str(remote[0]), int(remote[1])))

    @staticmethod
    def _point_results(result: CommandTaskResult) -> tuple[tuple[int, str, str], ...]:
        return tuple((p.index, p.state.name, p.status.name) for p in result.points)

    def _require_online(self) -> MasterRunner:
        if self._status.state is not LinkState.ONLINE or self._runner is None:
            raise SessionError("not connected")
        return self._runner

    async def _call(self, label: str, action: Callable[[MasterRunner], Awaitable[_T]]) -> _T:
        runner = self._require_online()
        try:
            result = await action(runner)
            refused = self._refusal(result)
            if refused is not None:
                raise RequestRejectedError(f"outstation refused it: {refused}", IIN(0))
            return result
        except asyncio.CancelledError:
            raise
        except (LinkError, ChannelError) as exc:
            if runner is self._runner and self._status.state is LinkState.ONLINE:
                await self._drop(exc)
            raise
        except MasterRunnerError as exc:
            if isinstance(exc, ResponseTimeoutError):
                self._stats.timeout()
            # A closed runner means the link is gone. An open one means the outstation answered
            # badly (a broken sequence walk, a control answer over several fragments): on a test
            # bench that is a finding to log, and the link stays up, as `run_polls()` retries it.
            if not runner.is_open:
                if runner is self._runner and self._status.state is LinkState.ONLINE:
                    await self._drop(exc)
                raise
            self._event(f"{label} failed: {_describe(exc)}", error=True)
            raise
        except Exception as exc:
            self._event(f"{label} failed: {_describe(exc)}", error=True)
            raise

    @staticmethod
    def _refusal(result: object) -> str | None:
        """Names of the refusal IIN bits in the last fragment of a response burst, if any.

        Only reads and the unsolicited switches come back as a burst; the runner already raises
        for refused controls, time syncs and clear restart.
        """
        if not isinstance(result, list) or not result or not isinstance(result[-1], ResponseInfo):
            return None
        bits = result[-1].iin & _REFUSED
        return "|".join(str(flag.name) for flag in IIN if flag & bits) or None

    async def _run_scan(self, scan: ScanSettings) -> None:
        if scan.kind is ScanKind.INTEGRITY:
            await self.integrity_poll()
        elif scan.kind is ScanKind.RANGE:
            await self.range_read(scan.group, scan.variation, scan.start, scan.stop)
        else:
            classes = {
                ScanKind.CLASS1: (True, False, False),
                ScanKind.CLASS2: (False, True, False),
                ScanKind.CLASS3: (False, False, True),
                ScanKind.CLASS123: (True, True, True),
            }[scan.kind]
            await self.class_poll(*classes)

    async def _listen(self) -> None:
        """Take unsolicited responses while no request is on the wire; the runner confirms them."""
        runner = self._runner
        while runner is not None and not self._stop.is_set():
            try:
                await runner.listen_unsolicited(timeout=_LISTEN_TIMEOUT)
            except (LinkError, ChannelError, MasterRunnerError) as exc:
                if runner is self._runner and self._status.state is LinkState.ONLINE:
                    await self._drop(exc)
                return

    async def _drop(self, exc: BaseException) -> None:
        generation = self._generation
        self._stats.dropped()
        self._set_status(state=LinkState.OFFLINE, error=_describe(exc), retry_at=None)
        self._event(f"link lost: {_describe(exc)}", error=True)
        await self._teardown()
        # The retry waits for the teardown, which would otherwise close the runner the retry opens.
        # A disconnect during the teardown moves the generation on and so cancels it.
        settings = self._settings
        if settings is not None and settings.auto_reconnect and generation == self._generation:
            self._set_status(retry_at=self._schedule_retry())

    def _schedule_retry(self) -> float:
        """Start the wait for the next automatic connect; returns when it begins."""
        delay = self._next_delay
        self._next_delay = min(delay * 2, self._backoff[1])
        self._cancel_retry()
        self._retry = asyncio.create_task(self._retry_after(delay))
        self._retries.add(self._retry)
        self._retry.add_done_callback(self._retries.discard)
        self._event(f"reconnecting in {delay:g} s")
        return time.monotonic() + delay

    async def _retry_after(self, delay: float) -> None:
        await asyncio.sleep(delay)
        connection = self._settings
        if connection is None or self._status.state is not LinkState.OFFLINE:
            return
        # From here on the attempt is cancelled as a connect in progress, not as a waiting retry.
        self._retry = None
        await self._open(connection, [state.settings for state in self._scheduler.states()])

    def _cancel_retry(self) -> bool:
        """Cancel the waiting retry; returns whether one was waiting."""
        retry, self._retry = self._retry, None
        if retry is None or retry.done() or retry is asyncio.current_task():
            return False
        retry.cancel()
        return True

    async def _teardown(self) -> None:
        self._stop.set()
        self._scheduler.stop()
        current = asyncio.current_task()
        others = [task for task in self._tasks if task is not current]
        for task in others:
            task.cancel()
        for task in others:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks = []
        runner, tap = self._runner, self._tap
        self._runner, self._tap = None, None
        await _close_quietly(runner, tap)

    def _record(self, raw: RawFrame) -> None:
        decode = self._decoders[raw.direction].decode(raw)
        self._log.add_frame(raw, decode)
        self._stats.frame(raw, decode)
        if decode.iin is not None:
            names = tuple(str(flag.name) for flag in IIN if flag & decode.iin)
            if names != self._status.iin:
                self._set_status(iin=names)

    def _event(self, text: str, *, error: bool = False) -> None:
        logger.info("%s", text)
        self._log.add_event(text, time.time(), error=error)

    def _set_status(self, **changes: object) -> None:
        current = self._status
        self._status = SessionStatus(
            state=changes.get("state", current.state),  # type: ignore[arg-type]
            error=changes.get("error", current.error),  # type: ignore[arg-type]
            iin=changes.get("iin", current.iin),  # type: ignore[arg-type]
            endpoints=changes.get("endpoints", current.endpoints),  # type: ignore[arg-type]
            retry_at=changes.get("retry_at", current.retry_at),  # type: ignore[arg-type]
        )
        self._on_status(self._status)
