"""Validating and persisting the web master's settings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dnp3.web.settings import (
    DEFAULT_SCANS,
    ConnectionSettings,
    ScanKind,
    ScanSettings,
    Settings,
    SettingsError,
    Transport,
    connection_from_dict,
    load_settings,
    save_settings,
    scan_from_dict,
    scans_from_list,
    settings_to_dict,
)


def test_defaults() -> None:
    settings = Settings()
    assert settings.connection == ConnectionSettings()
    assert settings.connection.transport is Transport.TCP and settings.connection.port == 20000
    assert settings.scans == DEFAULT_SCANS
    assert not settings.connection.auto_reconnect
    assert (
        ScanSettings("integrity", ScanKind.INTEGRITY, 3600.0),
        ScanSettings("events", ScanKind.CLASS123, 5.0),
    ) == DEFAULT_SCANS


def test_roundtrip_through_dict() -> None:
    settings = Settings(
        ConnectionSettings(transport=Transport.UDP, host="outstation", udp_local_port=20001, auto_reconnect=True),
        (ScanSettings("r", ScanKind.RANGE, 10.0, enabled=False, group=30, variation=1, start=0, stop=9),),
    )
    data = json.loads(json.dumps(settings_to_dict(settings)))
    assert connection_from_dict(data["connection"]) == settings.connection
    assert scans_from_list(data["scans"]) == settings.scans


def test_missing_keys_take_defaults() -> None:
    assert connection_from_dict({"host": "10.0.0.5"}) == ConnectionSettings(host="10.0.0.5")
    assert scan_from_dict({"id": "a", "kind": "class1", "interval": 2}) == ScanSettings("a", ScanKind.CLASS1, 2.0)


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"port": 0}, "port"),
        ({"port": 70000}, "port"),
        ({"port": "20000"}, "port"),
        ({"port": True}, "port"),
        ({"udp_local_port": -1}, "udp_local_port"),
        ({"outstation_address": 65520}, "outstation_address"),
        ({"master_address": 10}, "master_address"),
        ({"host": ""}, "host"),
        ({"host": "a b"}, "host"),
        ({"response_timeout": 0}, "response_timeout"),
        ({"transport": "serial"}, "transport"),
        ({"startup_integrity_poll": "yes"}, "startup_integrity_poll"),
        ({"auto_reconnect": 1}, "auto_reconnect"),
    ],
)
def test_invalid_connection(change: dict[str, Any], field: str) -> None:
    with pytest.raises(SettingsError, match=field):
        connection_from_dict(change)


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ({"id": "a", "kind": "class1", "interval": 0}, "interval"),
        ({"id": "a", "kind": "class1", "interval": 90000}, "interval"),
        ({"id": "a", "kind": "range", "interval": 5, "group": 30, "start": 5, "stop": 4}, "stop"),
        ({"id": "a", "kind": "range", "interval": 5, "group": 0}, "group"),
        ({"id": "a", "kind": "range", "interval": 5, "group": 30, "variation": 256}, "variation"),
        ({"id": "a b", "kind": "class1", "interval": 5}, "id"),
        ({"id": "", "kind": "class1", "interval": 5}, "id"),
        ({"id": "a", "kind": "class9", "interval": 5}, "kind"),
        ({"kind": "class1", "interval": 5}, "id"),
    ],
)
def test_invalid_scan(data: dict[str, Any], field: str) -> None:
    with pytest.raises(SettingsError, match=field):
        scan_from_dict(data)


def test_duplicate_scan_ids() -> None:
    item = {"id": "a", "kind": "class1", "interval": 5}
    with pytest.raises(SettingsError, match="id"):
        scans_from_list([item, item])


def test_scans_must_be_a_list_of_objects() -> None:
    with pytest.raises(SettingsError, match="scans"):
        scans_from_list("nope")  # type: ignore[arg-type]
    with pytest.raises(SettingsError, match="scan"):
        scans_from_list([3])  # type: ignore[list-item]


def test_missing_file_gives_defaults_without_warning(tmp_path: Path) -> None:
    assert load_settings(tmp_path / "settings.json") == (Settings(), None)


def test_corrupt_file_gives_defaults_with_warning(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{not json", encoding="utf-8")
    settings, warning = load_settings(path)
    assert settings == Settings()
    assert warning is not None and "settings.json" in warning


def test_out_of_range_file_gives_defaults_with_warning(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"connection": {"port": 0}, "scans": []}), encoding="utf-8")
    settings, warning = load_settings(path)
    assert settings == Settings()
    assert warning is not None and "port" in warning


def test_file_with_wrong_shape_gives_defaults_with_warning(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("[1, 2]", encoding="utf-8")
    settings, warning = load_settings(path)
    assert settings == Settings() and warning


def test_save_then_load(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    settings = Settings(ConnectionSettings(host="10.1.2.3"), ())
    save_settings(path, settings)
    assert load_settings(path) == (settings, None)
    assert list(tmp_path.iterdir()) == [path]


def test_save_creates_directory(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "dir" / "settings.json"
    save_settings(path, Settings())
    assert path.exists()


def test_file_without_scans_keeps_default_scans(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"connection": {"host": "10.0.0.7"}}), encoding="utf-8")
    assert load_settings(path) == (Settings(ConnectionSettings(host="10.0.0.7")), None)
