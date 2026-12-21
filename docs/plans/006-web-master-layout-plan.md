# Web master: one bottom panel and row controls, implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The web master shows the points at full width over one tabbed bottom panel (Frames, History, Control), with quick operate buttons on output rows and a server-kept log of every control sent.

**Architecture:** The server side gains three small things: frame numbers and the outstation on each control result (`Session`), a 200-entry control log in `WebState` sent in the snapshot, and supported control operations per binary output in the profile. The page's pure decision logic (which quick buttons, which mode, last control per point) goes in a new ES module `controls.js`, tested in Node like `trend.js`; `index.html`, `style.css` and `app.js` are restructured around one panel.

**Tech Stack:** Python 3.11+, aiohttp, pytest/pytest-asyncio; vanilla ES modules, no build step; Node for the JS module tests.

**Spec:** `docs/plans/006-web-master-layout.md` (approved). Read it before any task.

## Global Constraints

- No build step: plain files under `src/dnp3/web/static/`; new module `controls.js` beside `trend.js`.
- Palette, fonts, button styles and the top bar unchanged; light and dark schemes keep working.
- Everything from the outstation or the profile is inserted as text, never markup (`test_script_never_assigns_inner_html`).
- Control log: last **200** results, in memory only, oldest dropped first.
- Quick button order: Latch on, Latch off, Pulse on, Pulse off, Close, Trip. Fallback fill: Latch on, Latch off.
- Profile element → code: `supportLatchOn` latch_on, `supportLatchOff` latch_off, `supportPulseOn` pulse_on, `supportPulseOff` pulse_off, `supportTrip` trip, `supportClose` close, `supportSelectOperate` sbo, `supportDirectOperate` direct. Present = supported unless its text is `false` or `0` (case-insensitive).
- mypy strict, ruff (120 columns, double quotes), coverage ≥ 95%.
- Commits: conventional, one per task; never mention the plan or its number in code, comments, tests or commit messages.
- Tests on Windows: run only the touched test files. The full suite runs in WSL Debian (see Task 7), never `tests/unit/` or `tests/` on Windows.

## Review Focus

1. A control sent while offline (builder is None) or failing before any frame: `frames` must be null, not a reversed range. Pinned in Task 1.
2. A saved `profile.json` written before this change (no control keys) must still load. Pinned in Task 3.
3. A profile whose `supportedControlOperations` exists but is empty, or lists only unknown children: quick buttons fall back to last-sent, not zero buttons. Pinned in Tasks 3 and 4.
4. Picking points with arrow keys while the panel is collapsed must not expand it, and on the Control tab must not leave Control. Pinned in Task 5.
5. Clicking a row button must not pick the row (no tab switch, selection unchanged). Pinned in Task 6.

---

### Task 1: Frame range and outstation on each control result

**Files:**
- Modify: `src/dnp3/web/framelog.py` (`FrameLog`)
- Modify: `src/dnp3/web/session.py` (`CommandResultRow`, `Session.operate`, `Session._write_octet_string`)
- Test: `tests/unit/web/test_framelog.py`, `tests/unit/web/test_session.py`

**Interfaces:**
- Produces: `FrameLog.next_number -> int` (property: the number the next entry gets).
- Produces: `CommandResultRow.outstation: str = ""` (`f"{host}:{port}/{outstation_address}"` of the settings the session last opened; `""` if never), `CommandResultRow.frames: tuple[int, int] | None = None` (first and last log entry numbers added while the control ran; None if none were added).

- [ ] **Step 1: Write the failing tests**

```python
# test_framelog.py
def test_next_number_is_the_number_the_next_entry_gets() -> None:
    log = FrameLog()
    assert log.next_number == 1
    entry = log.add_event("x", 0.0)
    assert entry.number == 1 and log.next_number == 2
    log.clear()
    assert log.next_number == 2

# test_session.py
async def test_operate_records_its_frames_and_outstation(rig: Rig) -> None:
    session = await rig.connect()
    first = rig.log.next_number
    responder = answer_requests(rig.peer, 1, {FunctionCode.DIRECT_OPERATE: echo_reply(CommandStatus.SUCCESS)})
    row = await session.operate(ControlRequest(kind="crob", index=3, mode="direct", code="trip"))
    await responder
    assert row.frames == (first, rig.log.next_number - 1)
    assert row.frames[1] > row.frames[0]
    assert row.outstation.endswith(f"/{rig.settings.outstation_address}")

async def test_octet_string_frames_stop_before_the_read_back(rig: Rig) -> None:
    # The WRITE and its response only; the read-back READ comes after the range.
    ...  # as test_octet_string_write_then_read_back; assert row.frames[1] < rig.log.next_number - 1

async def test_control_while_offline_has_no_frames() -> None:
    # A Session never connected: operate raises SessionError, the emitted row has frames None and outstation "".
```

Use the rig's existing settings attribute for the outstation address (look at `Rig` in `test_session.py`; add a `settings` field to it if it has none).

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/web/test_framelog.py tests/unit/web/test_session.py -k "next_number or frames or offline_has" -v`
Expected: FAIL (`next_number` / `frames` / `outstation` missing).

- [ ] **Step 3: Implement**

`FrameLog.next_number` returns `self._next`. In `Session.operate` and `_write_octet_string`, read `self._log.next_number` before the request and again right after it resolves or raises; build the row with `frames=(first, after - 1) if after > first else None` and `outstation=self._outstation()`. For the octet string, take the second reading before `range_read`. `_outstation()` formats `self._settings` or returns `""`. Update the `CommandResultRow` docstring for the two fields.

- [ ] **Step 4: Run them to verify they pass**

Run: `uv run pytest tests/unit/web/test_framelog.py tests/unit/web/test_session.py -v`
Expected: PASS, including the existing operate tests.

- [ ] **Step 5: Commit**

```bash
git add src/dnp3/web/framelog.py src/dnp3/web/session.py tests/unit/web/test_framelog.py tests/unit/web/test_session.py
git commit -m "feat: record the frames and outstation of each web master control"
```

### Task 2: Server keeps the control log

**Files:**
- Modify: `src/dnp3/web/server.py` (`_command`, `WebState.__init__`, `snapshot`, `_handlers`)
- Test: `tests/unit/web/test_server.py`

**Interfaces:**
- Consumes: `CommandResultRow.outstation`, `.frames` (Task 1).
- Produces (websocket):
  - `command_result.result` gains `"outstation": str` and `"frames": [first, last] | null`.
  - snapshot gains `"controls": [result, ...]`, oldest first, at most 200.
  - client message `{"type": "control_log_clear"}` → broadcast `{"type": "control_log_cleared"}`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_command_results_kept_for_new_tabs(client: TestClient, peers: Peers) -> None:
    ws = await connected(client)
    await ws.send_json({"type": "command", "kind": "crob", "index": 1, "mode": "direct", "code": "latch_on"})
    result = (await receive(ws, "command_result"))["result"]
    assert {"outstation", "frames"} <= set(result)
    other = await client.ws_connect("/ws")
    assert (await receive(other, "snapshot"))["controls"] == [result]

def test_control_log_keeps_the_last_200(tmp_path: Path) -> None:
    # Feed 201 rows through the state's on_command callback; snapshot()["controls"] has 200,
    # the first is the second row fed.

async def test_control_log_clear(client: TestClient, peers: Peers) -> None:
    # After a command, send control_log_clear: every socket gets control_log_cleared,
    # and a new socket's snapshot has "controls": [].
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/web/test_server.py -k "control" -v`
Expected: FAIL (`controls` key missing, unknown message type `control_log_clear`).

- [ ] **Step 3: Implement**

`_MAX_CONTROLS = 200`; `self._controls: deque[dict[str, Any]] = deque(maxlen=_MAX_CONTROLS)`. `on_command` becomes a method that appends `_command(row)` and broadcasts it as today. `_command` adds `"outstation"` and `"frames"` (list or None). Snapshot adds `"controls": list(self._controls)`. Handler `"control_log_clear"` clears and broadcasts.

- [ ] **Step 4: Run them to verify they pass**

Run: `uv run pytest tests/unit/web/test_server.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/dnp3/web/server.py tests/unit/web/test_server.py
git commit -m "feat: keep the web master's last 200 control results for every tab"
```

### Task 3: Supported control operations from the profile

**Files:**
- Modify: `src/dnp3/web/profile.py` (`ProfilePoint`, `_section_points`, `profile_from_dict`, module docstring)
- Test: `tests/unit/web/test_profile.py`, `tests/unit/web/data/profile_sample.xml`

**Interfaces:**
- Produces: `ProfilePoint.control_operations: tuple[str, ...] = ()` (codes from `latch_on, latch_off, pulse_on, pulse_off, close, trip`, in that order) and `ProfilePoint.control_modes: tuple[str, ...] = ()` (from `sbo, direct`, in that order). Only binary output points get them. Both serialise as lists through `profile_to_dict` (asdict) and are validated in `profile_from_dict`.

- [ ] **Step 1: Write the failing tests**

```python
def test_binary_output_lists_its_supported_operations() -> None:
    profile = parse_profile(doc(
        "<binaryOutputPoints><dataPoints><binaryOutput><index>0</index>"
        "<supportedControlOperations><supportLatchOff /><supportSelectOperate />"
        "<supportLatchOn /><supportPulseOn>false</supportPulseOn><supportTrip>0</supportTrip>"
        "<somethingElse /></supportedControlOperations>"
        "</binaryOutput></dataPoints></binaryOutputPoints>"), "x.xml")
    point = profile.points[0]
    assert point.control_operations == ("latch_on", "latch_off")
    assert point.control_modes == ("sbo",)

def test_point_without_supported_operations_lists_none() -> None:
    # binaryOutput with no supportedControlOperations, and one with an empty one: both ().

def test_control_operations_survive_a_save_and_load() -> None:
    # profile_from_dict(profile_to_dict(p)) == p for a point with operations and modes.

def test_saved_profile_without_control_keys_loads() -> None:
    # profile_from_dict on a point dict lacking both keys: both ().

@pytest.mark.parametrize("field, value", [("control_operations", ["jump"]), ("control_modes", "sbo")])
def test_bad_control_operations_refused(field: str, value: object) -> None:
    # ProfileError naming the field.
```

Also replace the invented `<name>pulse</name>` child in `test_nested_names_are_not_point_fields` with `<supportPulseOn />`, keeping its assertion, and add a `supportedControlOperations` with `<supportLatchOn /><supportLatchOff />` to the binary output in `profile_sample.xml`.

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/web/test_profile.py -v`
Expected: FAIL on the new tests.

- [ ] **Step 3: Implement**

Map the element local names to codes (Global Constraints); read only the direct children of the point's `supportedControlOperations` child, only in the `binaryOutputPoints` section; keep codes in the fixed order. `profile_from_dict` accepts a missing key as `()`, otherwise requires a list of known codes.

- [ ] **Step 4: Run them to verify they pass**

Run: `uv run pytest tests/unit/web/test_profile.py tests/unit/web/test_server.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/dnp3/web/profile.py tests/unit/web/test_profile.py tests/unit/web/data/profile_sample.xml
git commit -m "feat: read binary outputs' supported control operations from the device profile"
```

### Task 4: Control decisions as a tested module

**Files:**
- Create: `src/dnp3/web/static/controls.js`
- Create: `tests/unit/web/test_controls.py` (Node runner as in `test_trend.py`)

**Interfaces (all exported, pure, JSON in and out):**
- `OPERATIONS: string[]` = `["latch_on", "latch_off", "pulse_on", "pulse_off", "close", "trip"]`
- `outstationLabel(connection) -> string`: `` `${host}:${port}/${outstation_address}` `` (same format as `CommandResultRow.outstation`).
- `controlKey(request) -> string`: point key `` `${type}:${index}` ``, type `binary_output` for kind `crob`, `analog_output` for `analog`, `octet_string` for `octet_string`.
- `lastControls(controls, outstation) -> {[key]: result}`: newest result per point among those whose `outstation` equals the argument.
- `rememberOperation(recent, code) -> string[]`: `code` first, then the others without it, at most 2.
- `quickOperations(point, recent) -> string[]`: the point's `control_operations` in `OPERATIONS` order when non-empty; else `recent` filled from `latch_on`, `latch_off` to 2 without repeats.
- `quickMode(point, sboChecked) -> "sbo" | "direct"`: the single entry of `point.control_modes` when it has exactly one; else from the checkbox. `point` may be undefined.

- [ ] **Step 1: Write the failing tests**

```python
def test_profile_operations_in_fixed_order() -> None:
    point = {"control_operations": ["trip", "latch_on", "pulse_on"], "control_modes": []}
    assert call("quickOperations", point, ["pulse_off"]) == ["latch_on", "pulse_on", "trip"]

@pytest.mark.parametrize("point", [None, {"control_operations": [], "control_modes": []}])
def test_without_profile_operations_repeat_the_last_two(point: Any) -> None:
    assert call("quickOperations", point, []) == ["latch_on", "latch_off"]
    assert call("quickOperations", point, ["pulse_on"]) == ["pulse_on", "latch_on"]
    assert call("quickOperations", point, ["latch_off", "pulse_on"]) == ["latch_off", "pulse_on"]

def test_remember_keeps_two_different_newest_first() -> None:
    assert call("rememberOperation", ["latch_on", "latch_off"], "latch_off") == ["latch_off", "latch_on"]
    assert call("rememberOperation", ["latch_on", "latch_off"], "pulse_on") == ["pulse_on", "latch_on"]

@pytest.mark.parametrize("modes, checked, mode", [
    (["sbo"], False, "sbo"), (["direct"], True, "direct"),
    ([], True, "sbo"), (["sbo", "direct"], False, "direct")])
def test_mode_follows_the_profile_when_it_allows_only_one(modes, checked, mode) -> None:
    assert call("quickMode", {"control_operations": [], "control_modes": modes}, checked) == mode

def test_last_control_per_point_for_this_outstation_only() -> None:
    # Three results: BO 0 at A, BO 0 at A (newer), BO 1 at B. lastControls(controls, A) has only
    # "binary_output:0" → the newer one.

def test_keys_and_labels() -> None:
    assert call("controlKey", {"kind": "analog", "index": 2}) == "analog_output:2"
    assert call("outstationLabel", {"host": "h", "port": 20000, "outstation_address": 10}) == "h:20000/10"
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/web/test_controls.py -v`
Expected: FAIL (module missing). Skipped instead means Node is not installed: install it before going on.

- [ ] **Step 3: Implement the module**

- [ ] **Step 4: Run them to verify they pass**

Run: `uv run pytest tests/unit/web/test_controls.py tests/unit/web/test_ui.py -v`
Expected: PASS (`test_ui_files_reference_each_other` and the wheel test still pass with the new file).

- [ ] **Step 5: Commit**

```bash
git add src/dnp3/web/static/controls.js tests/unit/web/test_controls.py
git commit -m "feat: decide the web master's quick control buttons in a tested module"
```

### Task 5: One bottom panel with Frames and History tabs

**Files:**
- Modify: `src/dnp3/web/static/index.html`, `style.css`, `app.js`
- Test: `tests/unit/web/test_ui.py`

**Interfaces (ids and functions later tasks use):**
- Markup inside `<main id="workspace">`: points section (`id="upper"`, full width; the `section.control` stays for now and moves in Task 6), one `<div id="divider" class="divider" role="separator">`, then `<section id="panel">` with:
  - `.panel-head`: `<nav id="panel-tabs" role="tablist">` holding `button#tab-frames`, `button#tab-history` (hidden while no point is picked; contains `span#history-title` and the × `#history-close`), `button#tab-control` (added in Task 6); then tool groups `#frames-tools` (today's log tools minus the toggle), `#history-tools` (view switch, count, CSV; trend legend and deadband stay in the trend view), shown only for the active tab; then `button#panel-toggle` (aria-expanded) at the far right.
  - bodies: `#log-panes` (unchanged inside), `#history-body` (today's `#history-table` and `#trend`), only the active one shown.
- Removed: `#history-divider`, the `#history` band header, `#log-toggle`; the `log-collapsed` class becomes `panel-collapsed` on `#workspace`.
- `app.js`: `state.panelTab` (`"frames" | "history" | "control"`, from `localStorage["panel-tab"]`); `showPanelTab(name)` (stores it, toggles tabs/tools/bodies, falls back to frames for history with no point); `setPanelCollapsed(collapsed)` (replaces `setLogCollapsed`, key `localStorage["panel-collapsed"]`); `showFrame(number)` (expands the panel, shows Frames, `selectEntry(number, true)`); `resizer($("divider"), $("panel"), 120)`.

Behaviour (spec, Tab behaviour): picking a point opens its history and calls `showPanelTab("history")` unless `state.panelTab === "control"`; it never expands a collapsed panel; it still fills the control form and silently selects the point's frame (`selectEntry(frame, false)`, no tab change). Clicking a tab expands the panel. History rows and the trend's frame click call `showFrame`. Closing history shows Frames. Returning to Frames scrolls to the newest unless paused.

- [ ] **Step 1: Rewrite the layout tests**

Replace `test_frame_log_can_be_collapsed`, `test_history_and_log_resize_against_the_points`, `test_history_stays_resizable_with_the_log_collapsed` and adapt `test_point_history_panel`, `test_history_shows_a_trend` (look inside `id="panel"` instead of `id="history"`):

```python
def test_one_panel_holds_frames_and_history() -> None:
    index = read("index.html")
    workspace = index[index.index('<main id="workspace"') :]
    order = [workspace.index(m) for m in ('id="upper"', 'id="divider"', 'id="panel"')]
    assert order == sorted(order)
    assert 'id="history-divider"' not in index and 'id="log-toggle"' not in index
    panel = workspace[workspace.index('id="panel"') :]
    for element_id in ("panel-tabs", "tab-frames", "tab-history", "panel-toggle", "log-panes", "history-body"):
        assert f'id="{element_id}"' in panel, element_id
    script = read("app.js")
    assert 'resizer($("divider"), $("panel")' in script
    assert '"panel-tab"' in script and '"panel-collapsed"' in script

def test_picking_a_point_neither_expands_the_panel_nor_leaves_control() -> None:
    body = function_body(read("app.js"), "pickPoint")
    assert 'showPanelTab("history")' in body and '"control"' in body
    assert "setPanelCollapsed" not in body

def test_frame_numbers_open_the_frames_tab() -> None:
    script = read("app.js")
    assert "showFrame(" in function_body(script, "historyRow")
    css = read("style.css")
    assert ".panel-collapsed #divider" in css
```

Add a `function_body(script, name)` helper next to `read` (the slicing that `test_reconnect_is_a_setting_with_a_countdown` already does inline) and use it there too.

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/web/test_ui.py -v`
Expected: FAIL on the new and adapted tests.

- [ ] **Step 3: Restructure `index.html`, `style.css`, `app.js` as above**

Style the tabs like mockup A (underline on the active tab, counts in the mono `.count` style). Keep `.points` filling the space; the panel keeps a stored height (`flex: 0 1 auto`), as `.log` does today.

- [ ] **Step 4: Run the UI and server tests**

Run: `uv run pytest tests/unit/web/test_ui.py tests/unit/web/test_server.py -v`
Expected: PASS.

- [ ] **Step 5: Look at it**

Run the app (`/run` skill or `uv run python -m dnp3.web` with the docker compose outstation, see `docs/web-master.md`), then check: tabs switch; History appears on a pick and × returns to Frames; collapse hides the bodies and survives a reload; arrow keys through points with the panel collapsed leave it collapsed; a history row's frame opens Frames on that frame; dark scheme.

- [ ] **Step 6: Commit**

```bash
git add src/dnp3/web/static tests/unit/web/test_ui.py
git commit -m "feat: put the web master's frame log and point history in one tabbed panel"
```

### Task 6: Control tab, control log and row buttons

**Files:**
- Modify: `src/dnp3/web/static/index.html`, `style.css`, `app.js`
- Test: `tests/unit/web/test_ui.py`

**Interfaces:**
- Consumes: Task 2's messages; Task 3's profile fields (`control_operations`, `control_modes` on `state.profile` entries); Task 4's exports (`import { ... } from "./controls.js"`); Task 5's `showPanelTab`, `showFrame`, `setPanelCollapsed`.
- Markup: `button#tab-control`; `#control-tools` holding `button#control-clear`; `#control-body` holding `form#control-form` (same field ids as today, laid out on one wrapping line) and a table with `tbody#control-rows` and `p#control-empty`. Removed: `section.control`, `#command-results`, `#results-clear`.
- Points table: two `th.op-col` headers, "Last control" and "Operate"; `#points-table` gets class `no-ops` on non-output tabs (`binary_output`, `analog_output`, `octet_string` are output tabs).
- `app.js`: `state.controls` (oldest first) from the snapshot, `command_result` (push, drop beyond 200) and `control_log_cleared`; `renderControls()` draws the log newest first and refreshes the Last control cells; `openControlForm(type, index)` (expands the panel, shows Control, sets kind and index, focuses Operation, Value or Text); `quickSend(index, code)`; recent operations in `localStorage` under `` `recent-ops:${outstationLabel(state.settings.connection)}:${index}` ``, updated with `rememberOperation` on every CROB sent (quick button or form).

Behaviour (spec, Row buttons and Control tab): BO rows get `quickOperations(point, recent)` buttons plus "…"; AO and octet string rows get "Set…". Row button clicks call `event.stopPropagation()` so the row is not picked. A quick button sends `kind: "crob"`, its code, on time, off time and count from the form, and `mode: quickMode(point, $("control-sbo").checked)`. Row buttons are disabled unless the link is online, the same way `control-send` is. Log columns: Sent, Point (with the profile name; entries for another outstation show `@ <outstation>`), Command, Mode, Result (failed styled as today), Frames (`first–last`, each number a button calling `showFrame`). `control-clear` sends `{"type": "control_log_clear"}`.

- [ ] **Step 1: Write the failing tests**

Replace `test_control_results_can_be_cleared` and add:

```python
def test_control_form_and_log_sit_in_the_control_tab() -> None:
    index = read("index.html")
    panel = index[index.index('id="panel"') :]
    for element_id in ("tab-control", "control-body", "control-form", "control-rows", "control-empty", "control-clear"):
        assert f'id="{element_id}"' in panel, element_id
    assert 'class="control"' not in index and 'id="command-results"' not in index
    script = read("app.js")
    assert 'from "./controls.js"' in script
    assert 'case "control_log_cleared"' in script and '"control_log_clear"' in script
    assert "msg.controls" in function_body(script, "handle")

def test_output_rows_get_operate_buttons_that_do_not_pick_the_row() -> None:
    script = read("app.js")
    row = function_body(script, "pointRow")
    assert "quickOperations(" in row and "stopPropagation" in row and "openControlForm(" in row
    assert "quickMode(" in function_body(script, "quickSend")
    assert "rememberOperation(" in script and "recent-ops:" in script
    css = read("style.css")
    assert ".no-ops .op-col" in css
```

Keep `test_octet_string_control_present`, `test_select_before_operate_is_one_checkbox` and `test_inactive_control_fields_are_disabled` passing unchanged (the field ids stay).

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/web/test_ui.py -v`
Expected: FAIL on the new tests.

- [ ] **Step 3: Implement as above**

- [ ] **Step 4: Run the web tests**

Run: `uv run pytest tests/unit/web/ -v`
Expected: PASS.

- [ ] **Step 5: Look at it**

With the compose outstation: Latch on/Latch off buttons operate and the row's Last control updates without changing the selection or tab; "…" opens Control with the index filled; Set… on an analog output focuses Value; a profile with `<supportLatchOn /><supportPulseOn />` on a point shows exactly those two buttons; without a profile, after sending Pulse on the buttons read Pulse on, Latch on; reload keeps the log; Clear empties it in a second tab too; a frame number opens that frame; buttons disabled while offline.

- [ ] **Step 6: Commit**

```bash
git add src/dnp3/web/static tests/unit/web/test_ui.py
git commit -m "feat: operate web master outputs from their rows and log every control sent"
```

### Task 7: User guide and full verification

**Files:**
- Modify: `docs/web-master.md` (points, point history, trend, controls and frame log sections)

- [ ] **Step 1: Update the guide**

Describe the one panel and its three tabs, collapse and resize, the pick rules (History opens unless on Control; collapsed stays collapsed), row buttons and how their operations are chosen (profile `supportedControlOperations`, else the last two sent), the Control tab's log (200 entries, kept until the server restarts, per outstation for Last control). Remove the text about the separate history band and its divider.

- [ ] **Step 2: Lint, types, format**

Run: `uv run ruff check src/ tests/ && uv run ruff format --check src/ tests/ && uv run mypy src/`
Expected: no errors.

- [ ] **Step 3: Full suite in WSL with coverage**

Delegate to the `haiku-runner` agent: in WSL Debian, from `/mnt/c/Users/Karl/Documents/python/dnp3py`, `UV_PROJECT_ENVIRONMENT=~/.venvs/dnp3py SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0 UV_LINK_MODE=copy ~/.local/bin/uv sync --python 3.14`, then `PYTHONPATH=$PWD/src ~/.venvs/dnp3py/bin/python -m pytest tests/ --cov=src/dnp3 --cov-fail-under=95`.
Expected: all pass, coverage ≥ 95%. Node must be on the WSL path, or the JS tests show as skipped: report skips.

- [ ] **Step 4: Commit**

```bash
git add docs/web-master.md
git commit -m "docs: describe the web master's bottom panel and row controls"
```
