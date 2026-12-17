"""The browser files ship with the package and fit together."""

from __future__ import annotations

import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from dnp3.web.server import create_app

ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / "src" / "dnp3" / "web" / "static"


async def test_ui_files_reference_each_other(tmp_path: Path) -> None:
    async with TestClient(TestServer(create_app(data_dir=tmp_path))) as client:
        index = await (await client.get("/")).text()
        assert '<script type="module" src="/static/app.js">' in index
        assert '<link rel="stylesheet" href="/static/style.css">' in index
        js = await client.get("/static/app.js")
        css = await client.get("/static/style.css")
        assert "javascript" in js.headers["Content-Type"] and "text/css" in css.headers["Content-Type"]


def test_every_element_the_script_looks_up_exists() -> None:
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    wanted = set(re.findall(r"""\$\(["']([\w-]+)["']\)""", script))
    assert {"log-list", "point-rows", "control-form", "scan-rows", "connect-form"} <= wanted
    present = set(re.findall(r'id="([\w-]+)"', index))
    assert wanted <= present, sorted(wanted - present)


def test_script_never_assigns_inner_html() -> None:
    # Summaries, values and octet strings come from the outstation; text only, never markup.
    assert "innerHTML" not in (STATIC / "app.js").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to build the wheel")
def test_wheel_includes_static(tmp_path: Path) -> None:
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path)],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    [wheel] = tmp_path.glob("*.whl")
    names = zipfile.ZipFile(wheel).namelist()
    assert {"dnp3/web/static/index.html", "dnp3/web/static/app.js", "dnp3/web/static/style.css"} <= set(names)


def test_profile_controls_present() -> None:
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    for element_id in ("profile-load", "profile-clear", "profile-file", "profile-name"):
        assert f'id="{element_id}"' in index
    assert 'accept=".xml' in index
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert '"profile_load"' in script and '"profile_clear"' in script and 'case "profile"' in script


def test_octet_string_control_present() -> None:
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'name="kind" value="octet_string"' in index
    assert re.search(r'id="control-text"[^>]*maxlength="255"', index)
    assert re.search(r'id="control-text"[^>]*pattern="\[ -~\]\+"', index)
    assert 'id="control-mode"' in index


def test_control_results_can_be_cleared() -> None:
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert re.search(r'<button type="button" id="results-clear"[^>]*hidden', index)
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert '$("results-clear").addEventListener("click"' in script


def test_frame_log_can_be_collapsed() -> None:
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert re.search(r'<button type="button" id="log-toggle"[^>]*aria-expanded="true"', index)
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert '$("log-toggle").addEventListener("click"' in script
    assert '"log-collapsed"' in script
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert ".log-collapsed .log-panes" in css and ".log-collapsed .divider" in css


def test_inactive_control_fields_are_disabled() -> None:
    # Browsers validate hidden fields but skip disabled ones: an invalid value left in a
    # hidden field would otherwise block the send without showing why.
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    body = script[script.index("function showControlFields") :]
    body = body[: body.index("\n}\n")]
    assert ".disabled = " in body
    for group in ("crob-fields", "analog-fields", "octet-fields"):
        assert f'"{group}"' in body
