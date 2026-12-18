"""Connection settings and the scan table, validated and saved as JSON.

Everything here arrives from a browser or from a file on a volume, so every
field is checked for type and range before it can reach the master.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeVar

# Link addresses 0xFFF0-0xFFFF are reserved (IEEE 1815-2012 9.2.5.1 Table 9-4).
MAX_LINK_ADDRESS = 0xFFEF
MAX_PORT = 65535
MAX_HOST_LENGTH = 253
MIN_RESPONSE_TIMEOUT = 0.1
MAX_RESPONSE_TIMEOUT = 60.0
MIN_SCAN_INTERVAL = 1.0
MAX_SCAN_INTERVAL = 86400.0
MAX_INDEX = 65535
MAX_GROUP = 255
_SCAN_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_STARTUP_FLAGS = (
    "disable_unsolicited_on_startup",
    "time_sync_on_startup",
    "startup_integrity_poll",
    "enable_unsolicited_on_startup",
)
_E = TypeVar("_E", bound=StrEnum)


class SettingsError(ValueError):
    """A setting is missing, of the wrong type, or out of range."""


class Transport(StrEnum):
    TCP = "tcp"
    UDP = "udp"


class ScanKind(StrEnum):
    INTEGRITY = "integrity"
    CLASS1 = "class1"
    CLASS2 = "class2"
    CLASS3 = "class3"
    CLASS123 = "class123"
    RANGE = "range"


@dataclass(frozen=True)
class ScanSettings:
    """One row of the scan table. The range fields matter only for `ScanKind.RANGE`."""

    id: str
    kind: ScanKind
    interval: float
    enabled: bool = True
    group: int = 0
    variation: int = 0
    start: int = 0
    stop: int = 0


@dataclass(frozen=True)
class ConnectionSettings:
    """How to reach the outstation, which startup steps to run on connect, and whether to retry a lost link."""

    transport: Transport = Transport.TCP
    host: str = "127.0.0.1"
    port: int = 20000
    master_address: int = 1
    outstation_address: int = 10
    response_timeout: float = 5.0
    udp_local_port: int = 0
    disable_unsolicited_on_startup: bool = True
    time_sync_on_startup: bool = False
    startup_integrity_poll: bool = True
    enable_unsolicited_on_startup: bool = True
    auto_reconnect: bool = False


DEFAULT_SCANS = (
    ScanSettings("integrity", ScanKind.INTEGRITY, 3600.0),
    ScanSettings("events", ScanKind.CLASS123, 5.0),
)


@dataclass(frozen=True)
class Settings:
    connection: ConnectionSettings = field(default_factory=ConnectionSettings)
    scans: tuple[ScanSettings, ...] = DEFAULT_SCANS


def _int(data: Mapping[str, object], name: str, default: int, low: int, high: int) -> int:
    value = data.get(name, default)
    # bool is an int subclass; a JSON true is not a port.
    if not isinstance(value, int) or isinstance(value, bool):
        raise SettingsError(f"{name} must be an integer")
    if not low <= value <= high:
        raise SettingsError(f"{name} must be between {low} and {high}")
    return value


def _float(data: Mapping[str, object], name: str, default: float, low: float, high: float) -> float:
    value = data.get(name, default)
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise SettingsError(f"{name} must be a number")
    if not low <= value <= high:
        raise SettingsError(f"{name} must be between {low:g} and {high:g}")
    return float(value)


def _bool(data: Mapping[str, object], name: str, default: bool) -> bool:
    value = data.get(name, default)
    if not isinstance(value, bool):
        raise SettingsError(f"{name} must be true or false")
    return value


def _choice(data: Mapping[str, object], name: str, default: _E, enum: type[_E]) -> _E:
    value = data.get(name, default)
    try:
        if not isinstance(value, str):
            raise ValueError(value)
        return enum(value)
    except ValueError:
        raise SettingsError(f"{name} must be one of {', '.join(enum)}") from None


def connection_from_dict(data: Mapping[str, object]) -> ConnectionSettings:
    """Validate connection settings; missing keys take defaults."""
    default = ConnectionSettings()
    host = data.get("host", default.host)
    if not isinstance(host, str) or not host or len(host) > MAX_HOST_LENGTH or any(c.isspace() for c in host):
        raise SettingsError(f"host must be a host name or address of 1 to {MAX_HOST_LENGTH} characters")
    master = _int(data, "master_address", default.master_address, 0, MAX_LINK_ADDRESS)
    outstation = _int(data, "outstation_address", default.outstation_address, 0, MAX_LINK_ADDRESS)
    if master == outstation:
        raise SettingsError("master_address must differ from outstation_address")
    return ConnectionSettings(
        transport=_choice(data, "transport", default.transport, Transport),
        host=host,
        port=_int(data, "port", default.port, 1, MAX_PORT),
        master_address=master,
        outstation_address=outstation,
        response_timeout=_float(
            data, "response_timeout", default.response_timeout, MIN_RESPONSE_TIMEOUT, MAX_RESPONSE_TIMEOUT
        ),
        udp_local_port=_int(data, "udp_local_port", default.udp_local_port, 0, MAX_PORT),
        **{name: _bool(data, name, getattr(default, name)) for name in _STARTUP_FLAGS},
        auto_reconnect=_bool(data, "auto_reconnect", default.auto_reconnect),
    )


def scan_from_dict(data: Mapping[str, object]) -> ScanSettings:
    """Validate one scan row."""
    scan_id = data.get("id")
    if not isinstance(scan_id, str) or not _SCAN_ID.match(scan_id):
        raise SettingsError("id must be 1 to 32 letters, digits, '-' or '_'")
    kind = _choice(data, "kind", ScanKind.INTEGRITY, ScanKind)
    interval = _float(data, "interval", 0.0, MIN_SCAN_INTERVAL, MAX_SCAN_INTERVAL)
    enabled = _bool(data, "enabled", True)
    if kind is not ScanKind.RANGE:
        return ScanSettings(scan_id, kind, interval, enabled)
    group = _int(data, "group", 0, 1, MAX_GROUP)
    variation = _int(data, "variation", 0, 0, MAX_GROUP)
    start = _int(data, "start", 0, 0, MAX_INDEX)
    stop = _int(data, "stop", 0, 0, MAX_INDEX)
    if stop < start:
        raise SettingsError("stop must not be below start")
    return ScanSettings(scan_id, kind, interval, enabled, group, variation, start, stop)


def scans_from_list(items: Sequence[Mapping[str, object]]) -> tuple[ScanSettings, ...]:
    """Validate a scan table; ids must be unique."""
    if not isinstance(items, list | tuple):
        raise SettingsError("scans must be a list")
    scans = []
    for item in items:
        if not isinstance(item, Mapping):
            raise SettingsError("each scan must be an object")
        scans.append(scan_from_dict(item))
    ids = [scan.id for scan in scans]
    if len(set(ids)) != len(ids):
        raise SettingsError("scan id must be unique")
    return tuple(scans)


def settings_to_dict(settings: Settings) -> dict[str, Any]:
    return {"connection": asdict(settings.connection), "scans": [asdict(scan) for scan in settings.scans]}


def load_settings(path: Path) -> tuple[Settings, str | None]:
    """Load settings, falling back to defaults with a warning when the file is unusable."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings(), None
    except OSError as exc:
        return Settings(), f"cannot read {path}: {exc}; using defaults"
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise SettingsError("top level must be an object")
        connection = data.get("connection", {})
        if not isinstance(connection, dict):
            raise SettingsError("connection must be an object")
        scans = scans_from_list(data["scans"]) if "scans" in data else DEFAULT_SCANS
        return Settings(connection_from_dict(connection), scans), None
    except (ValueError, TypeError) as exc:
        return Settings(), f"ignored {path}: {exc}; using defaults"


def write_json_atomic(path: Path, data: object) -> None:
    """Write atomically, so a crash mid-write leaves the old file intact."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def save_settings(path: Path, settings: Settings) -> None:
    write_json_atomic(path, settings_to_dict(settings))
