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
    assert {"log-list", "point-rows", "writer", "scan-rows", "connect-form"} <= wanted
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
        "dnp3/web/static/controls.js",
        "dnp3/web/static/view.js",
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
    assert 'id="octet-fields"' in index
    assert re.search(r'id="control-text"[^>]*maxlength="255"', index)
    assert re.search(r'id="control-text"[^>]*pattern="\[ -~\]\+"', index)
    assert 'id="control-mode"' in index


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def function_body(script: str, name: str) -> str:
    """The source of one top-level `function name(...) { ... }` in a script."""
    body = script[script.index(f"function {name}") :]
    return body[: body.index("\n}\n")]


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
    history = index[index.index('id="panel"') :]
    for element_id in ("point-name", "history-rows", "history-csv", "point-close", "history-empty"):
        assert f'id="{element_id}"' in history, element_id
    script = read("app.js")
    assert 'case "history"' in script and 'type: "history"' in script
    assert "/download/history.csv" in script


def test_history_shows_a_trend() -> None:
    index = read("index.html")
    history = index[index.index('id="panel"') :]
    for element_id in ("history-view", "trend", "trend-chart", "trend-deadband", "trend-stats", "trend-tip"):
        assert f'id="{element_id}"' in history, element_id
    script = read("app.js")
    assert 'from "./trend.js"' in script
    assert "createElementNS" in script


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
    body = function_body(script, "renderStatus")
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


def test_one_panel_holds_point_frames_and_commands() -> None:
    index = read("index.html")
    workspace = index[index.index('<main id="workspace"') :]
    order = [workspace.index(m) for m in ('id="upper"', 'id="divider"', 'id="panel"')]
    assert order == sorted(order)
    assert 'id="history-divider"' not in index and 'id="log-toggle"' not in index
    panel = workspace[workspace.index('id="panel"') :]
    for element_id in (
        "panel-tabs",
        "tab-point",
        "tab-frames",
        "tab-commands",
        "panel-toggle",
        "log-panes",
        "history-body",
    ):
        assert f'id="{element_id}"' in panel, element_id
    script = read("app.js")
    assert 'resizer($("divider"), $("panel")' in script
    assert '"panel-tab"' in script and '"panel-collapsed"' in script
    # The points fill what the panel leaves, so the divider moves nothing but the points.
    assert re.search(r"\.upper \{[^}]*flex: 1", read("style.css"))


def test_panel_tabs_stay_in_one_order() -> None:
    # Tabs that come and go move the others; Point is always there and stays first.
    index = read("index.html")
    tabs = index[index.index('<nav id="panel-tabs"') :]
    tabs = tabs[: tabs.index("</nav>")]
    assert re.findall(r'id="tab-(\w+)"', tabs) == ["point", "frames", "commands"]
    assert not re.search(r'role="tab"[^>]* hidden', tabs)
    assert '$("tab-point").hidden' not in read("app.js")


def test_each_tabs_tools_sit_on_a_bar_under_the_tabs() -> None:
    index = read("index.html")
    head = index[index.index('<div class="panel-head">') :]
    head = head[: head.index('<div class="panel-bar">')]
    assert "panel-tools" not in head and 'id="panel-toggle"' in head
    bar = index[index.index('<div class="panel-bar">') :]
    for element_id in ("point-tools", "frames-tools", "commands-tools"):
        assert f'id="{element_id}"' in bar, element_id


def test_point_bar_names_the_point_in_full() -> None:
    index = read("index.html")
    tools = index[index.index('id="point-tools"') :]
    tools = tools[: tools.index('id="history-view"')]
    for element_id in ("point-kind", "point-name", "point-value"):
        assert f'id="{element_id}"' in tools, element_id
    assert 'id="history-title"' not in index
    css = read("style.css")
    rule = re.search(r"\.point-name \{([^}]*)\}", css)
    assert rule and "max-width" not in rule.group(1)


def test_closing_the_point_keeps_its_tab() -> None:
    assert "showPanelTab" not in function_body(read("app.js"), "closeHistory")


def test_point_tab_shows_a_point_commands_among_its_reports() -> None:
    script = read("app.js")
    assert "pointTimeline(" in function_body(script, "renderHistory")
    assert "commands" in function_body(script, "renderHistory")
    assert "commandRow" in script
    assert re.search(r"tr\.command td \{", read("style.css"))


def test_picking_a_point_neither_expands_the_panel_nor_leaves_commands() -> None:
    body = function_body(read("app.js"), "pickPoint")
    assert 'showPanelTab("point")' in body and '"commands"' in body
    assert "setPanelCollapsed" not in body


def test_frame_numbers_open_the_frames_tab() -> None:
    script = read("app.js")
    assert "showFrame(" in function_body(script, "historyRow")
    assert "showFrame(" in function_body(script, "renderTrend()")
    css = read("style.css")
    assert ".panel-collapsed #divider" in css


def test_command_log_sits_in_the_commands_tab() -> None:
    index = read("index.html")
    panel = index[index.index('id="panel"') :]
    for element_id in ("tab-commands", "commands-body", "control-rows", "control-clear"):
        assert f'id="{element_id}"' in panel, element_id
    assert 'id="other-point"' not in panel and 'id="tab-control"' not in index
    assert 'class="control"' not in index and 'id="command-results"' not in index
    script = read("app.js")
    assert 'from "./controls.js"' in script
    assert 'case "control_log_cleared"' in script and '"control_log_clear"' in script
    assert "msg.controls" in function_body(script, "handle")


def test_output_rows_get_one_write_button_after_value() -> None:
    index = read("index.html")
    head = index[index.index('<table id="points-table"') :]
    head = head[: head.index("</thead>")]
    cells = re.findall(r"<th[^>]*>([^<]*)</th>", head)
    assert cells[cells.index("Scaled") + 1] == "Write"
    assert "Operate" not in cells and "Last control" not in cells
    script = read("app.js")
    row = function_body(script, "pointRow")
    assert "openWriter(" in row and "stopPropagation" in row and "Write…" in row
    assert "quickOperations(" not in row


def test_one_writer_form_moves_between_hosts() -> None:
    index = read("index.html")
    assert index.count('id="writer"') == 1 and 'id="control-form"' not in index
    assert 'name="kind"' not in index and 'id="control-index"' not in index
    more = index[index.index('<details id="writer-more"') :]
    more = more[: more.index("</details>")]
    for field in ("control-code", "control-on-time", "control-variation", "control-sbo"):
        assert f'id="{field}"' in more, field
    script = read("app.js")
    assert "placeWriter()" in function_body(script, "renderPoints")
    assert "placeWriter()" in function_body(script, "redrawRow")
    assert "quickOperations(" in function_body(script, "renderWriter")
    assert "initialValue(" in function_body(script, "openWriter")


def test_writer_fields_of_other_kinds_are_disabled() -> None:
    # Browsers validate hidden fields but skip disabled ones: an invalid value left in a
    # hidden field would otherwise block the send without showing why.
    body = function_body(read("app.js"), "renderWriter")
    assert ".disabled = " in body
    for group in ("crob-fields", "analog-fields", "octet-fields"):
        assert f'"{group}"' in body


def test_writer_closes_on_escape_outside_click_and_lost_row() -> None:
    script = read("app.js")
    assert "closeWriter()" in function_body(script, "placeWriter")
    keydown = script[script.index('$("points-scroll").addEventListener("keydown"') :]
    keydown = keydown[: keydown.index("});")]
    assert 'closest("#writer")' in keydown
    assert script.count('event.key === "Escape"') >= 1 and "closeWriter()" in script


def test_writer_shows_running_then_the_newest_result() -> None:
    body = function_body(read("app.js"), "renderWriter")
    assert "writerPending(" in body and "outcomeText(" in body and "frameRange(" in body


def test_another_point_opens_the_writer_in_a_points_menu() -> None:
    index = read("index.html")
    start = index.index('<div class="tabs-row">')
    row = index[start : index.index('<div id="points-scroll"', start)]
    other = menu(row, "other-menu")
    assert "Write to index" in other[: other.index("</summary>")]
    assert other.index('id="other-point"') < other.index('id="other-writer"')
    assert re.search(r'id="other-index"[^>]*max="65535"', other)
    script = read("app.js")
    assert "openWriter(" in script and '"menu"' in script
    # The writer's quick buttons are redrawn on click, so the menu is found on the dispatch path.
    assert "composedPath()" in script[script.index('document.addEventListener("click", (event) => closeMenus') :][:200]


def test_history_count_names_what_it_counts() -> None:
    body = function_body(read("app.js"), "renderHistory")
    assert '"report"' in body and '"command"' in body


def test_writer_form_is_held_not_looked_up() -> None:
    # Clearing the table while the writer sits under a row detaches the form, and a detached form
    # can no longer be found by id: the script keeps the one reference it took at load.
    script = read("app.js")
    assert script.count('$("writer")') == 1
    assert 'const writerForm = $("writer");' in script


def test_send_button_state_belongs_to_the_open_point() -> None:
    # Every point's box reuses one Send button: busy state kept on the button would follow it to
    # the next point, so it is drawn from that point's pending request instead.
    script = read("app.js")
    assert 'button: $("control-send")' not in script and "button: sendButton" not in script
    body = function_body(script, "renderWriter")
    assert 'sendButton.classList.toggle("busy", pending)' in body


def test_a_press_that_starts_in_the_writer_does_not_close_it() -> None:
    # Selecting text in a field and releasing outside the box still clicks outside it.
    script = read("app.js")
    assert 'document.addEventListener("pointerdown"' in script
    assert "function insideWriter" in script and "pressedInside" in script


def test_octet_text_starts_empty_for_each_point() -> None:
    assert '$("control-text").value = ""' in function_body(read("app.js"), "openWriter")


def test_writer_lines_up_under_its_write_button() -> None:
    script = read("app.js")
    body = function_body(script, "alignWriter")
    assert 'querySelector("td.ops")' in body and "marginLeft" in body and "--caret" in body
    assert "alignWriter()" in function_body(script, "placeWriter")
    assert "alignWriter()" in function_body(script, "renderWriter")
    css = read("style.css")
    assert re.search(r"\.writer \{[^}]*width: fit-content", css)
    assert "var(--caret" in css


def test_analog_variation_defaults_to_automatic() -> None:
    index = read("index.html")
    select = index[index.index('<select id="control-variation">') :]
    select = select[: select.index("</select>")]
    assert re.search(r'<option value="auto" selected>Automatic</option>', select)
    assert 'id="analog-auto"' in index
    script = read("app.js")
    assert "autoVariation(" in script
    assert "analogVariation()" in script
