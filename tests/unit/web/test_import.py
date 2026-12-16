"""The web GUI is an optional extra; the core package stays dependency-free."""

from __future__ import annotations

import importlib
import sys
import tomllib
from pathlib import Path

import pytest

PYPROJECT = Path(__file__).resolve().parents[3] / "pyproject.toml"


def test_import_without_aiohttp_names_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = {name: module for name, module in sys.modules.items() if name == "dnp3.web" or name.startswith("dnp3.web.")}
    for name in saved:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "aiohttp", None)
    try:
        with pytest.raises(ImportError, match=r"dnp3py\[web\]"):
            importlib.import_module("dnp3.web")
    finally:
        sys.modules.pop("dnp3.web", None)
        sys.modules.update(saved)


def test_core_has_no_dependencies() -> None:
    meta = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    assert meta["project"]["dependencies"] == []
    assert any(dep.startswith("aiohttp") for dep in meta["project"]["optional-dependencies"]["web"])
