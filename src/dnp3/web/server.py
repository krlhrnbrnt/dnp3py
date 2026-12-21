"""HTTP and websocket server for the web master.

One websocket per browser tab. The server owns all state, so every open tab
shows the same session. Every message from a browser is validated before it
can reach the master; a bad one is answered with an `error` message and the
socket stays open.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import math
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, replace
from importlib.resources import files
from pathlib import Path, PureWindowsPath
from typing import Any, Literal
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from dnp3.master import AnalogOutputVariation
from dnp3.master.master import OCTET_STRING_MAX_LENGTH
from dnp3.web.decode import TreeNode
from dnp3.web.export import Endpoints, to_pcap, to_text
from dnp3.web.framelog import FrameLog, LogEntry
from dnp3.web.points import PointRow, PointType, history_csv
from dnp3.web.profile import (
    MAX_PROFILE_BYTES,
    PointProfile,
    ProfileError,
    load_profile,
    parse_profile,
    profile_to_dict,
    save_profile,
)
from dnp3.web.scans import ScanState
from dnp3.web.session import (
    ChannelFactory,
    CommandResultRow,
    ControlRequest,
    Session,
    SessionError,
    SessionStatus,
    default_channel,
)
from dnp3.web.settings import (
    Settings,
    SettingsError,
    Transport,
    connection_from_dict,
    load_settings,
    save_settings,
    scans_from_list,
    settings_to_dict,
)
from dnp3.web.stats import CommStats

logger = logging.getLogger(__name__)

_FLUSH_INTERVAL = 0.1
_SNAPSHOT_LOG = 500
# Control results kept for tabs that open later.
_MAX_CONTROLS = 200
_MAX_PAGE = 1000
_MAX_INDEX = 65535
_MAX_COUNT = 255
_MAX_MILLIS = 0xFFFFFFFF
_MAX_GROUP = 255
_MAX_FILE_NAME = 255
_MAX_REQUEST_ID = 64
# Base64 grows data by 4/3; checking the text length first avoids decoding an oversized upload.
_MAX_PROFILE_BASE64 = 4 * -(-MAX_PROFILE_BYTES // 3)
# A profile upload is the largest message a browser sends; aiohttp's default 4 MiB limit would close the socket.
_MAX_MESSAGE = _MAX_PROFILE_BASE64 + 64 * 1024
_STATIC_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
_CROB_CODES = ("latch_on", "latch_off", "pulse_on", "pulse_off", "trip", "close")
_ACTIONS = (
    "enable_unsolicited",
    "disable_unsolicited",
    "time_sync",
    "clear_restart",
    "delay_measure",
    "warm_restart",
    "cold_restart",
)

STATE: web.AppKey[WebState] = web.AppKey("state")


class MessageError(ValueError):
    """A browser message is malformed."""


def _int(msg: Mapping[str, Any], name: str, low: int, high: int, default: int | None = None) -> int:
    value = msg.get(name, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise MessageError(f"{name} must be an integer from {low} to {high}")
    return value


def _bool(msg: Mapping[str, Any], name: str) -> bool:
    value = msg.get(name, False)
    if not isinstance(value, bool):
        raise MessageError(f"{name} must be true or false")
    return value


def _request_id(msg: Mapping[str, Any]) -> str | None:
    """The page's id for a request, echoed in the "done" reply once the request has finished."""
    if "id" not in msg:
        return None
    request_id = msg["id"]
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= _MAX_REQUEST_ID:
        raise MessageError(f"id must be text of 1 to {_MAX_REQUEST_ID} characters")
    return request_id


def _choice(msg: Mapping[str, Any], name: str, options: tuple[str, ...], default: str | None = None) -> str:
    value = msg.get(name, default)
    if value not in options:
        raise MessageError(f"{name} must be one of {', '.join(options)}")
    return str(value)


def control_from_message(msg: Mapping[str, Any]) -> ControlRequest:
    """Validate a `command` message into a `ControlRequest`."""
    kind = _choice(msg, "kind", ("crob", "analog", "octet_string"))
    index = _int(msg, "index", 0, _MAX_INDEX)
    if kind == "octet_string":
        text = msg.get("text")
        # Printable ASCII only: one octet per character, and what is read back shows as the same text.
        if not (
            isinstance(text, str)
            and 1 <= len(text) <= OCTET_STRING_MAX_LENGTH
            and text.isascii()
            and text.isprintable()
        ):
            raise MessageError(f"text must be 1 to {OCTET_STRING_MAX_LENGTH} printable ASCII characters")
        return ControlRequest(kind="octet_string", index=index, mode="direct", text=text)
    mode = _choice(msg, "mode", ("direct", "sbo"))
    if kind == "crob":
        return ControlRequest(
            kind="crob",
            index=index,
            mode=mode,  # type: ignore[arg-type]
            code=_choice(msg, "code", _CROB_CODES, "latch_on"),  # type: ignore[arg-type]
            on_time=_int(msg, "on_time", 0, _MAX_MILLIS, 1000),
            off_time=_int(msg, "off_time", 0, _MAX_MILLIS, 1000),
            count=_int(msg, "count", 0, _MAX_COUNT, 1),
        )
    value = msg.get("value")
    if not isinstance(value, int | float) or isinstance(value, bool) or not math.isfinite(value):
        raise MessageError("value must be a finite number")
    variation = _int(msg, "variation", 1, 4, int(AnalogOutputVariation.INT32))
    return ControlRequest(
        kind="analog",
        index=index,
        mode=mode,  # type: ignore[arg-type]
        value=float(value),
        variation=AnalogOutputVariation(variation),
    )


def _tree(nodes: tuple[TreeNode, ...]) -> list[dict[str, Any]]:
    return [
        {"label": node.label, "children": _tree(node.children), "spans": [list(span) for span in node.spans]}
        for node in nodes
    ]


def _entry(entry: LogEntry) -> dict[str, Any]:
    return {
        "number": entry.number,
        "time": entry.time,
        "kind": entry.kind.value,
        "direction": entry.direction.value if entry.direction is not None else None,
        "length": len(entry.data),
        "summary": entry.summary,
        "error": entry.error,
    }


def _status(status: SessionStatus) -> dict[str, Any]:
    endpoints = status.endpoints
    # Seconds rather than a time: the browser's clock need not agree with the server's.
    retry_in = max(status.retry_at - time.monotonic(), 0.0) if status.retry_at is not None else None
    return {
        "state": status.state.value,
        "error": status.error,
        "iin": list(status.iin),
        "endpoints": asdict(endpoints) if endpoints is not None else None,
        "retry_in": retry_in,
    }


def _row(row: PointRow) -> dict[str, Any]:
    data = asdict(row)
    data["type"] = row.type.value
    data["flags"] = list(row.flags)
    return data


def _command(row: CommandResultRow) -> dict[str, Any]:
    request = asdict(row.request)
    request["variation"] = int(row.request.variation)
    return {
        "time": row.time,
        "request": request,
        "points": [{"index": i, "state": s, "status": c} for i, s, c in row.points],
        "error": row.error,
        "outstation": row.outstation,
        "frames": list(row.frames) if row.frames is not None else None,
    }


class WebState:
    """Everything the server shares between sockets."""

    def __init__(self, data_dir: Path, max_frames: int, channel_factory: ChannelFactory) -> None:
        self.path = data_dir / "settings.json"
        self.settings, self.warning = load_settings(self.path)
        self.profile_path = data_dir / "profile.json"
        self.profile, self.profile_warning = load_profile(self.profile_path)
        self.log = FrameLog(max_frames)
        self.sockets: set[web.WebSocketResponse] = set()
        self._points: dict[tuple[str, int], PointRow] = {}
        self._entries: list[LogEntry] = []
        self._scans: list[ScanState] = []
        self._tasks: set[asyncio.Task[None]] = set()
        self._flusher: asyncio.Task[None] | None = None
        self._stats_sent: CommStats | None = None
        self._controls: deque[dict[str, Any]] = deque(maxlen=_MAX_CONTROLS)
        self.session = Session(
            log=self.log,
            on_status=lambda status: self.broadcast({"type": "status", "status": _status(status)}),
            on_points=self._queue_points,
            on_scans=self._queue_scans,
            on_command=self.on_command,
            channel_factory=channel_factory,
        )
        self.session.on_points_cleared = self._clear_points
        self.session.set_scans(self.settings.scans)
        self.log.subscribe(self._entries.append)
        for warning in (self.warning, self.profile_warning):
            if warning is not None:
                self.log.add_event(warning, time.time(), error=True)

    # -- lifecycle ------------------------------------------------------------

    async def start(self, app: web.Application) -> None:
        self._flusher = asyncio.create_task(self._flush_forever())

    async def stop(self, app: web.Application) -> None:
        if self._flusher is not None:
            self._flusher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._flusher
        for task in list(self._tasks):
            task.cancel()
        await self.session.disconnect()
        for ws in list(self.sockets):
            await ws.close()

    # -- outgoing -------------------------------------------------------------

    def broadcast(self, message: dict[str, Any]) -> None:
        text = json.dumps(message)
        for ws in list(self.sockets):
            if not ws.closed:
                self.spawn(ws.send_str(text))

    def spawn(self, coro: Awaitable[None]) -> None:
        async def run() -> None:
            with contextlib.suppress(ConnectionError, RuntimeError):
                await coro

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def on_command(self, row: CommandResultRow) -> None:
        result = _command(row)
        self._controls.append(result)
        self.broadcast({"type": "command_result", "result": result})

    def _clear_points(self) -> None:
        self._points.clear()
        self.broadcast({"type": "points_cleared"})

    def _queue_points(self, rows: list[PointRow]) -> None:
        for row in rows:
            self._points[(row.type.value, row.index)] = row

    def _queue_scans(self, states: list[ScanState]) -> None:
        self._scans = states
        self.broadcast(self.scans_message())

    def scans_message(self) -> dict[str, Any]:
        now = time.monotonic()
        scans = []
        for state in self.session.scheduler.states():
            data = asdict(state.settings)
            data.update(
                last_run=state.last_run,
                last_result=state.last_result,
                running=state.running,
                due_in=max(state.next_due - now, 0.0) if state.next_due is not None else None,
            )
            scans.append(data)
        return {"type": "scans", "scans": scans}

    def flush(self) -> None:
        """Send batched point and log updates; batching keeps a busy link from flooding the browser."""
        if self._points:
            rows = [_row(row) for row in self._points.values()]
            self._points.clear()
            self.broadcast({"type": "points", "rows": rows})
        if self._entries:
            entries = [_entry(entry) for entry in self._entries]
            self._entries.clear()
            self.broadcast({"type": "log", "entries": entries})
        self._send_stats()

    def _send_stats(self) -> None:
        stats = self.session.stats.snapshot()
        if stats != self._stats_sent:
            self._stats_sent = stats
            self.broadcast({"type": "stats", "stats": asdict(stats)})

    async def _flush_forever(self) -> None:
        while True:
            await asyncio.sleep(_FLUSH_INTERVAL)
            self.flush()

    def snapshot(self) -> dict[str, Any]:
        return {
            "type": "snapshot",
            "status": _status(self.session.status),
            "settings": settings_to_dict(self.settings),
            "scans": self.scans_message()["scans"],
            "points": [_row(row) for row in self.session.points.rows()],
            "log": [_entry(entry) for entry in self.log.entries(limit=_SNAPSHOT_LOG)],
            "controls": list(self._controls),
            "profile": self._profile_dict(),
            "stats": asdict(self.session.stats.snapshot()),
            "warning": "; ".join(w for w in (self.warning, self.profile_warning) if w is not None) or None,
        }

    def _profile_dict(self) -> dict[str, Any] | None:
        return profile_to_dict(self.profile) if self.profile is not None else None

    def set_profile(self, ws: web.WebSocketResponse, profile: PointProfile | None) -> None:
        """Keep, save and broadcast the profile; a failed write is reported but the profile is still used."""
        self.profile = profile
        try:
            save_profile(self.profile_path, profile)
        except OSError as exc:
            message = f"could not save the profile to {self.profile_path}: {exc}"
            self.log.add_event(message, time.time(), error=True)
            self.spawn(self._error(ws, None, MessageError(message)))
        else:
            self.profile_warning = None
        self.broadcast({"type": "profile", "profile": self._profile_dict()})

    def save(self, ws: web.WebSocketResponse, settings: Settings) -> None:
        """Keep the settings and write them; a failed write is reported but does not stop the action."""
        self.settings = settings
        try:
            save_settings(self.path, settings)
        except OSError as exc:
            message = f"could not save settings to {self.path}: {exc}"
            self.log.add_event(message, time.time(), error=True)
            self.spawn(self._error(ws, None, MessageError(message)))
            return
        self.warning = None

    def endpoints(self) -> Endpoints:
        if self.session.status.endpoints is not None:
            return self.session.status.endpoints
        connection = self.settings.connection
        transport: Literal["tcp", "udp"] = "udp" if connection.transport is Transport.UDP else "tcp"
        return Endpoints(transport, ("192.0.2.1", 0), (connection.host, connection.port))

    # -- incoming -------------------------------------------------------------

    async def handle(self, ws: web.WebSocketResponse, text: str) -> None:
        msg_type: str | None = None
        request_id: str | None = None
        try:
            try:
                msg = json.loads(text)
            except ValueError:
                raise MessageError("message is not JSON") from None
            kind = msg.get("type") if isinstance(msg, dict) else None
            if not isinstance(kind, str):
                raise MessageError("message must be an object with a type")
            msg_type = kind
            request_id = _request_id(msg)
            handler = self._handlers().get(kind)
            if handler is None:
                raise MessageError(f"unknown message type {kind!r}")
            action = handler(ws, msg)
            if action is not None:
                self.spawn(self._run(ws, kind, action, request_id))
            else:
                await self._done(ws, kind, request_id, ok=True)
        except (MessageError, SettingsError, ProfileError, SessionError, KeyError) as exc:
            await self._error(ws, msg_type, exc)
            await self._done(ws, msg_type, request_id, ok=False)

    async def _run(
        self, ws: web.WebSocketResponse, msg_type: str, action: Awaitable[Any], request_id: str | None
    ) -> None:
        try:
            result = await action
        except Exception as exc:
            await self._error(ws, msg_type, exc)
            await self._done(ws, msg_type, request_id, ok=False)
        else:
            # A control the outstation answered but refused is not an error, yet it did not succeed.
            refused = isinstance(result, CommandResultRow) and any(status != "SUCCESS" for *_, status in result.points)
            await self._done(ws, msg_type, request_id, ok=not refused)

    @staticmethod
    async def _done(ws: web.WebSocketResponse, msg_type: str | None, request_id: str | None, *, ok: bool) -> None:
        # Only the page that sent the request learns it finished, so only its button stops waiting.
        if request_id is not None and not ws.closed:
            await ws.send_json({"type": "done", "id": request_id, "ok": ok, "request_type": msg_type})

    @staticmethod
    async def _error(ws: web.WebSocketResponse, msg_type: str | None, exc: BaseException) -> None:
        text = str(exc).strip("'") or type(exc).__name__
        if not ws.closed:
            await ws.send_json({"type": "error", "message": text, "request_type": msg_type})

    def _handlers(
        self,
    ) -> dict[str, Callable[[web.WebSocketResponse, dict[str, Any]], Awaitable[Any] | None]]:
        return {
            "connect": self._on_connect,
            "disconnect": lambda ws, msg: self.session.disconnect(),
            "read": self._on_read,
            "action": self._on_action,
            "command": lambda ws, msg: self.session.operate(control_from_message(msg)),
            "scans": self._on_scans,
            "scan_now": lambda ws, msg: self.session.run_scan_now(str(msg.get("id"))),
            "log_page": self._on_log_page,
            "frame": self._on_frame,
            "log_clear": self._on_log_clear,
            "control_log_clear": self._on_control_log_clear,
            "profile_load": self._on_profile_load,
            "profile_clear": lambda ws, msg: self.set_profile(ws, None),
            "history": self._on_history,
            "stats_reset": self._on_stats_reset,
        }

    def _on_connect(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> Awaitable[None]:
        connection = msg.get("connection")
        if not isinstance(connection, dict):
            raise MessageError("connection must be an object")
        settings = replace(self.settings, connection=connection_from_dict(connection))
        self.save(ws, settings)
        self.broadcast({"type": "settings", "settings": settings_to_dict(settings)})
        return self.session.connect(settings.connection, settings.scans)

    def _on_read(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> Awaitable[None]:
        kind = _choice(msg, "kind", ("integrity", "class", "range"))
        if kind == "integrity":
            return self.session.integrity_poll()
        if kind == "class":
            return self.session.class_poll(_bool(msg, "class_1"), _bool(msg, "class_2"), _bool(msg, "class_3"))
        group = _int(msg, "group", 1, _MAX_GROUP)
        variation = _int(msg, "variation", 0, _MAX_GROUP)
        start = _int(msg, "start", 0, _MAX_INDEX)
        stop = _int(msg, "stop", 0, _MAX_INDEX)
        if stop < start:
            raise MessageError("stop must not be below start")
        return self.session.range_read(group, variation, start, stop)

    def _on_action(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> Awaitable[None]:
        name = _choice(msg, "name", _ACTIONS)
        action: Callable[[], Awaitable[str | None]] = getattr(self.session, name)

        async def run() -> None:
            # Actions with a result to read, such as a measured delay, return it as text.
            text = await action()
            if text is not None:
                self.broadcast({"type": "notice", "message": text})

        return run()

    def _on_scans(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> None:
        scans = scans_from_list(msg.get("scans"))  # type: ignore[arg-type]
        self.save(ws, replace(self.settings, scans=scans))
        self.session.set_scans(scans)

    def _on_log_page(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> Awaitable[None]:
        before = _int(msg, "before", 1, 2**63)
        limit = _int(msg, "limit", 1, _MAX_PAGE)
        entries = [_entry(e) for e in self.log.entries(before=before, limit=limit)]
        return ws.send_json({"type": "log_page", "before": before, "entries": entries})

    def _on_frame(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> Awaitable[None]:
        number = _int(msg, "number", 1, 2**63)
        entry = self.log.get(number)
        if entry is None:
            raise MessageError(f"frame {number} is no longer in the log")
        return ws.send_json({"type": "frame", "number": number, "tree": _tree(entry.tree), "hex": entry.data.hex(" ")})

    def _on_profile_load(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> None:
        name = msg.get("name")
        if not isinstance(name, str) or not 1 <= len(name) <= _MAX_FILE_NAME:
            raise MessageError(f"name must be a file name of 1 to {_MAX_FILE_NAME} characters")
        data = msg.get("data")
        if not isinstance(data, str):
            raise MessageError("data must be the file in base64")
        if len(data) > _MAX_PROFILE_BASE64:
            raise MessageError(f"profile is larger than {MAX_PROFILE_BYTES // 1_000_000} MB")
        try:
            raw = base64.b64decode(data, validate=True)
        except binascii.Error:
            raise MessageError("data must be the file in base64") from None
        # Browsers may send a full path; PureWindowsPath splits on both separators.
        self.set_profile(ws, parse_profile(raw, PureWindowsPath(name).name))

    def _on_history(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> Awaitable[None]:
        point_type = PointType(_choice(msg, "point_type", tuple(PointType)))
        index = _int(msg, "index", 0, _MAX_INDEX)
        rows = [_row(row) for row in self.session.points.history(point_type, index)]
        return ws.send_json({"type": "history", "point_type": point_type.value, "index": index, "rows": rows})

    def _on_stats_reset(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> None:
        self.session.stats.reset()
        self._send_stats()

    def _on_control_log_clear(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> None:
        self._controls.clear()
        self.broadcast({"type": "control_log_cleared"})

    def _on_log_clear(self, ws: web.WebSocketResponse, msg: dict[str, Any]) -> None:
        self.log.clear()
        self._entries.clear()
        self.broadcast({"type": "log_cleared"})


async def _index(request: web.Request) -> web.Response:
    return _static_file("index.html")


async def _static(request: web.Request) -> web.Response:
    return _static_file(request.match_info["name"])


def _static_file(name: str) -> web.Response:
    suffix = Path(name).suffix
    # Only plain file names of known types; nothing with a path separator can escape the folder.
    if "/" in name or "\\" in name or suffix not in _STATIC_TYPES:
        raise web.HTTPNotFound
    resource = files("dnp3.web") / "static" / name
    if not resource.is_file():
        raise web.HTTPNotFound
    return web.Response(body=resource.read_bytes(), content_type=_STATIC_TYPES[suffix], charset="utf-8")


async def _websocket(request: web.Request) -> web.WebSocketResponse:
    state = request.app[STATE]
    # Browsers let any page open a websocket to any host, so without this check a page from
    # another site could operate the outstation through a tab on this machine.
    origin = request.headers.get("Origin")
    if origin is not None and urlsplit(origin).netloc != request.host:
        raise web.HTTPForbidden(text="cross-origin websocket refused")
    ws = web.WebSocketResponse(heartbeat=30.0, max_msg_size=_MAX_MESSAGE)
    await ws.prepare(request)
    state.flush()
    # Join before the snapshot goes out: entries logged while it is sent then reach this tab too.
    state.sockets.add(ws)
    await ws.send_json(state.snapshot())
    try:
        async for msg in ws:
            if msg.type is WSMsgType.TEXT:
                await state.handle(ws, msg.data)
    finally:
        state.sockets.discard(ws)
    return ws


def _download_name(suffix: str) -> str:
    return f"dnp3-log-{time.strftime('%Y%m%d-%H%M%S')}.{suffix}"


async def _download_text(request: web.Request) -> web.Response:
    state = request.app[STATE]
    return web.Response(
        text=to_text(state.log.entries()),
        content_type="text/plain",
        headers={"Content-Disposition": f"attachment; filename={_download_name('txt')}"},
    )


async def _download_pcap(request: web.Request) -> web.Response:
    state = request.app[STATE]
    return web.Response(
        body=to_pcap(state.log.entries(), state.endpoints()),
        content_type="application/vnd.tcpdump.pcap",
        headers={"Content-Disposition": f"attachment; filename={_download_name('pcap')}"},
    )


def _history_name(point_type: PointType, index: int) -> str:
    return f"dnp3-{point_type.value}-{index}-{time.strftime('%Y%m%d-%H%M%S')}.csv"


async def _download_history(request: web.Request) -> web.Response:
    state = request.app[STATE]
    try:
        point_type = PointType(request.query["type"])
        index = int(request.query["index"])
    except (KeyError, ValueError):
        raise web.HTTPBadRequest(text="type must be a point type and index a point index") from None
    if not 0 <= index <= _MAX_INDEX:
        raise web.HTTPBadRequest(text=f"index must be from 0 to {_MAX_INDEX}")
    return web.Response(
        text=history_csv(state.session.points.history(point_type, index)),
        content_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={_history_name(point_type, index)}"},
    )


def create_app(
    *,
    data_dir: Path,
    max_frames: int = 50_000,
    channel_factory: ChannelFactory = default_channel,
) -> web.Application:
    """Build the web application around one session."""
    state = WebState(data_dir, max_frames, channel_factory)
    app = web.Application()
    app[STATE] = state
    app.on_startup.append(state.start)
    app.on_cleanup.append(state.stop)
    app.router.add_get("/", _index)
    app.router.add_get("/static/{name}", _static)
    app.router.add_get("/ws", _websocket)
    app.router.add_get("/download/log.txt", _download_text)
    app.router.add_get("/download/log.pcap", _download_pcap)
    app.router.add_get("/download/history.csv", _download_history)
    return app
