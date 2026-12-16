"""Command line of python -m dnp3.web."""

from __future__ import annotations

from pathlib import Path

import pytest

from dnp3.web.__main__ import parse_args


def test_parse_args_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DNP3_WEB_DATA", raising=False)
    args = parse_args([])
    assert (args.host, args.port, args.data_dir, args.max_frames) == ("0.0.0.0", 8080, Path("dnp3-web-data"), 50_000)


def test_env_data_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DNP3_WEB_DATA", "/data")
    assert parse_args([]).data_dir == Path("/data")


def test_options() -> None:
    args = parse_args(["--host", "127.0.0.1", "--port", "9000", "--data-dir", "x", "--max-frames", "10"])
    assert (args.host, args.port, args.data_dir, args.max_frames) == ("127.0.0.1", 9000, Path("x"), 10)


def test_rejects_bad_port() -> None:
    with pytest.raises(SystemExit):
        parse_args(["--port", "0"])
