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
    assert {
        "dnp3/web/static/index.html",
        "dnp3/web/static/app.js",
        "dnp3/web/static/trend.js",
        "dnp3/web/static/style.css",
    } <= set(names)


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
    assert ".log-collapsed .log-panes" in css and ".log-collapsed #divider" in css


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def menu(index: str, menu_id: str) -> str:
    """The markup of one `<details class="menu">`; menus never nest another `<details>`."""
    start = index.index(f'<details id="{menu_id}" class="menu')
    return index[start : index.index("</details>", start)]


def test_connection_settings_sit_in_a_popover() -> None:
    index = read("index.html")
    popover = menu(index, "connection")
    for element_id in (
        "connect-form",
        "transport",
        "host",
        "port",
        "master-address",
        "outstation-address",
        "response-timeout",
        "udp-local-port",
        "disable-unsolicited-on-startup",
        "time-sync-on-startup",
        "startup-integrity-poll",
        "enable-unsolicited-on-startup",
        "auto-reconnect",
        "connect-button",
    ):
        assert f'id="{element_id}"' in popover, element_id
    outside = index.replace(popover, "")
    assert 'id="link-summary"' in outside and 'id="disconnect-button"' in outside
    script = read("app.js")
    assert '$("disconnect-button").addEventListener("click"' in script
    # The server refuses a connect while a link is up, so a reconnect disconnects first.
    assert "pendingConnect" in script


def test_reads_and_outstation_actions_sit_in_menus() -> None:
    index = read("index.html")
    reads = menu(index, "read-menu")
    for which in ("class1", "class2", "class3"):
        assert f'data-read="{which}"' in reads
    assert 'id="range-form"' in reads
    assert 'data-read="integrity"' in index.replace(reads, "")
    actions = menu(index, "outstation-menu")
    for name in (
        "enable_unsolicited",
        "disable_unsolicited",
        "time_sync",
        "clear_restart",
        "delay_measure",
        "warm_restart",
        "cold_restart",
    ):
        assert f'data-action="{name}"' in actions
    script = read("app.js")
    assert "function closeMenus" in script and '"Escape"' in script


def test_scans_open_from_a_chip() -> None:
    scans = menu(read("index.html"), "scans")
    assert 'id="scan-summary"' in scans[: scans.index("</summary>")]
    assert 'id="scan-table"' in scans and 'id="scan-add"' in scans


def test_profile_controls_sit_in_a_menu() -> None:
    index = read("index.html")
    profile = menu(index, "profile-menu")
    assert 'id="profile-name"' in profile[: profile.index("</summary>")]
    for element_id in ("profile-load", "profile-clear", "profile-file"):
        assert f'id="{element_id}"' in profile, element_id
    start = index.index('<div class="tabs-row">')
    row = index[start : index.index('<div id="points-scroll"', start)]
    assert "profile-" not in row


def test_select_before_operate_is_one_checkbox() -> None:
    index = read("index.html")
    assert re.search(r'<input type="checkbox" id="control-sbo" checked>', index)
    assert 'name="mode"' not in index
    assert '$("control-sbo").checked' in read("app.js")


def test_frame_downloads_sit_in_an_export_menu() -> None:
    export = menu(read("index.html"), "export-menu")
    assert 'id="download-text"' in export and 'id="download-pcap"' in export


def test_inactive_control_fields_are_disabled() -> None:
    # Browsers validate hidden fields but skip disabled ones: an invalid value left in a
    # hidden field would otherwise block the send without showing why.
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    body = script[script.index("function showControlFields") :]
    body = body[: body.index("\n}\n")]
    assert ".disabled = " in body
    for group in ("crob-fields", "analog-fields", "octet-fields"):
        assert f'"{group}"' in body


def test_points_can_be_searched() -> None:
    index = read("index.html")
    start = index.index('<div class="tabs-row">')
    row = index[start : index.index('<div id="points-scroll"', start)]
    assert re.search(r'<input id="point-search" type="search"', row)
    script = read("app.js")
    assert '$("point-search").addEventListener("input"' in script
    body = script[script.index("function tabKeys") :]
    body = body[: body.index("\n}\n")]
    assert "matches(" in body


def test_tab_counts_stay_compact() -> None:
    # A profile with many unreported points must not make the tab strip wrap onto more rows.
    script = read("app.js")
    body = script[script.index("function renderTabs") :]
    body = body[: body.index("\n}\n")]
    assert "missing`" not in body and "extra`" not in body
    assert "${reported}/${expected}" in body
    assert "title:" in body
    css = read("style.css")
    assert re.search(r"\.tabs \{[^}]*flex-wrap: nowrap", css)


def test_restarts_ask_for_confirmation_and_notices_show() -> None:
    script = read("app.js")
    assert "data-confirm" in read("index.html")
    assert "confirm(" in script
    assert 'case "notice"' in script


def test_point_history_panel() -> None:
    index = read("index.html")
    history = index[index.index('id="history"') :]
    for element_id in ("history-title", "history-rows", "history-csv", "history-close", "history-empty"):
        assert f'id="{element_id}"' in history, element_id
    script = read("app.js")
    assert 'case "history"' in script and 'type: "history"' in script
    assert "/download/history.csv" in script


def test_history_and_log_resize_against_the_points() -> None:
    # The history and the frame log each keep their own height and the points fill the rest,
    # so each divider resizes the section below it and moves nothing but the points.
    index = read("index.html")
    workspace = index[index.index('<main id="workspace"') :]
    order = [
        workspace.index(marker)
        for marker in ('id="upper"', 'id="history-divider"', 'id="history"', 'id="divider"', 'id="log"')
    ]
    assert order == sorted(order)
    assert re.search(r'<div id="history-divider" class="divider"[^>]*role="separator"', workspace)
    script = read("app.js")
    assert 'resizer($("history-divider"), $("history")' in script and 'resizer($("divider"), $("log")' in script
    css = read("style.css")
    assert re.search(r"\.upper \{[^}]*flex: 1", css)


def test_history_shows_a_trend() -> None:
    index = read("index.html")
    history = index[index.index('id="history"') :]
    for element_id in ("history-view", "trend", "trend-chart", "trend-deadband", "trend-stats", "trend-tip"):
        assert f'id="{element_id}"' in history, element_id
    script = read("app.js")
    assert 'from "./trend.js"' in script
    assert "createElementNS" in script


def test_history_stays_resizable_with_the_log_collapsed() -> None:
    css = read("style.css")
    assert ".log-collapsed #divider" in css
    assert ".log-collapsed #history-divider" not in css
    script = read("app.js")
    body = script[script.index("function resizer") :]
    body = body[: body.index("\n}\n")]
    assert '"log-collapsed"' not in body


def test_stale_points_and_a_down_link_are_dimmed() -> None:
    script = read("app.js")
    assert "row.stale" in script and '"link-down"' in script
    css = read("style.css")
    assert "tr.stale" in css and ".link-down" in css


def test_stats_open_from_a_menu() -> None:
    stats = menu(read("index.html"), "stats-menu")
    for element_id in ("stats-summary", "stats-rows", "stats-since", "stats-reset"):
        assert f'id="{element_id}"' in stats, element_id
    script = read("app.js")
    assert 'case "stats"' in script and '"stats_reset"' in script
    for field in ("timeouts", "refused", "response_ms_avg", "bad_frames", "malformed", "link_drops"):
        assert f'"{field}"' in script, field


def test_reconnect_is_a_setting_with_a_countdown() -> None:
    script = read("app.js")
    assert '["auto-reconnect", "auto_reconnect"]' in script
    body = script[script.index("function renderStatus") :]
    body = body[: body.index("\n}\n")]
    # While a retry waits, Disconnect stays offered to stop it.
    assert "retry_in" in body and '$("disconnect-button").hidden' in body
    assert "function tickRetry" in script


def test_arrow_keys_move_through_the_points() -> None:
    index = read("index.html")
    points = index[index.index('<section class="points"') :]
    assert re.search(r'<div id="points-scroll" class="scroll" tabindex="0"', points)
    script = read("app.js")
    assert '$("points-scroll").addEventListener("keydown"' in script
    body = script[script.index("function stepPoint") :]
    body = body[: body.index("\n}\n")]
    assert "tr.pick" in body and "scrollIntoView" in body
    handler = script[script.index('$("points-scroll").addEventListener("keydown"') :]
    handler = handler[: handler.index("\n});\n")]
    assert '"ArrowDown"' in handler and '"ArrowUp"' in handler and "preventDefault" in handler
