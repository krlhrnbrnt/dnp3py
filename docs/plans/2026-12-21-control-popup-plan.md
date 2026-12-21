# Web master: write to a point from its row, implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Output rows get one **Write…** button next to Value that opens a box under the row holding only that point's fields and the outcome of its newest control; the Operate and Last control columns and the bottom-panel form go away.

**Architecture:** One persistent `<form id="writer">` element is moved between two hosts: a `<tr class="writer-row">` inserted under the point's row, or `#other-writer` at the top of the Control tab. Moving (not rebuilding) keeps typed input across the frequent table redraws. Pure decisions (failed or not, outcome text, prefill value) go in `controls.js` and are tested in Node; the rest is `index.html`, `style.css`, `app.js`, checked by the structural tests in `test_ui.py` and by hand in a browser.

**Tech Stack:** vanilla ES modules, no build step; pytest; Node for `controls.js` tests.

**Spec:** `docs/plans/2026-12-21-control-popup-design.md` (approved). Read it before any task.

## Global Constraints

- No server or message changes. Requests keep the existing `command` message shape.
- Everything from the outstation or the profile is inserted as text, never markup (`test_script_never_assigns_inner_html`).
- Quick operations and mode keep today's rules: `quickOperations(point, recent)`, `quickMode(point, sboChecked)`, recent operations in `localStorage` under `recent-ops:<outstation>:<index>`.
- Only one writer box open at a time. Escape or a click outside it closes it; it stays open after a send.
- Copy: button "Write…", toggle "More options", other-point line "Write to another point", history count "`N` reports of this point".
- Comments follow CLAUDE.md: why, not what; never mention this plan.
- Tests on Windows: only the touched files (`tests/unit/web/test_controls.py`, `tests/unit/web/test_ui.py`). Full suite in WSL Debian (Task 4).

## Review Focus

1. Arrow keys typed in a writer field (number inputs use Up/Down) must not move the point selection; the points table's keydown handler must ignore events from inside `#writer`. Pinned in Task 2.
2. A table redraw (new points arriving every scan) while the user is typing in the box must keep the box open, in place, with its typed text and focus. Pinned in Task 2 (`placeWriter` called from `renderPoints` and `redrawRow`), checked by hand in Task 4.
3. The box's point leaving view (tab switch, filter, search) must close the box, not leave it orphaned or attached to another row. Pinned in Task 2.
4. An analog output never reported, or reported with a non-numeric value, prefills 0, not "undefined" or NaN. Pinned in Task 1.
5. A control running when the box is reopened, or finished while the box is closed, shows the right state: "running" from the pending requests, else the newest result. Pinned in Task 2 (`writerPending`).

---

### Task 1: Outcome and prefill decisions in `controls.js`

**Files:**
- Modify: `src/dnp3/web/static/controls.js`
- Modify: `src/dnp3/web/static/app.js` (drop its own `controlFailed` and `pointStatus`; import instead)
- Test: `tests/unit/web/test_controls.py`

**Interfaces:**
- Produces: `controlFailed(result) -> boolean`: true when `result.error` is set or any `result.points[i].status !== "SUCCESS"` (moved from app.js unchanged).
- Produces: `pointStatus(p) -> string`: `"success"` for SUCCESS, else `` `${p.state} ${p.status}` `` (moved unchanged).
- Produces: `outcomeText(result) -> string`: `result.error` if set, else `pointStatus` of the entry in `result.points` whose `index === result.request.index`, else `""`.
- Produces: `initialValue(row) -> number`: `row.value` when `row` is set and `typeof row.value === "number"` and finite, else `0`.

- [ ] **Step 1: Write the failing tests**

```python
def test_outcome_is_the_error_or_the_operated_points_status() -> None:
    req = {"kind": "crob", "index": 3}
    assert call("outcomeText", {"request": req, "error": "timeout", "points": []}) == "timeout"
    ok = {"request": req, "error": None, "points": [{"index": 3, "state": "OPERATE", "status": "SUCCESS"}]}
    assert call("outcomeText", ok) == "success"
    bad = {"request": req, "error": None, "points": [{"index": 3, "state": "SELECT", "status": "NOT_SUPPORTED"}]}
    assert call("outcomeText", bad) == "SELECT NOT_SUPPORTED"
    assert call("outcomeText", {"request": req, "error": None, "points": []}) == ""
    assert call("controlFailed", bad) is True and call("controlFailed", ok) is False


@pytest.mark.parametrize(
    "row, value",
    [(None, 0), ({"value": 12.5}, 12.5), ({"value": -3}, -3), ({"value": "x"}, 0), ({"value": True}, 0)],
)
def test_analog_prefill_is_the_numeric_value_else_zero(row: Any, value: float) -> None:
    assert call("initialValue", row) == value
```

`NaN` cannot cross JSON; the finite check is covered by reading the code.

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/unit/web/test_controls.py -v`
Expected: the two new tests FAIL (`controls.outcomeText is not a function`).

- [ ] **Step 3: Implement the four exports in `controls.js` and import `controlFailed`, `pointStatus` in `app.js` in place of its local copies**

- [ ] **Step 4: Run to verify they pass**

Run: `uv run pytest tests/unit/web/test_controls.py tests/unit/web/test_ui.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add src/dnp3/web/static/controls.js src/dnp3/web/static/app.js tests/unit/web/test_controls.py
git commit -m "refactor: decide the web master's control outcome text and analog prefill in the tested module"
```

---

### Task 2: Write… column and the writer box under the row

**Files:**
- Modify: `src/dnp3/web/static/index.html`
- Modify: `src/dnp3/web/static/style.css`
- Modify: `src/dnp3/web/static/app.js`
- Test: `tests/unit/web/test_ui.py`

**Interfaces:**
- Consumes: `controlFailed`, `outcomeText`, `initialValue` (Task 1); existing `quickOperations`, `quickMode`, `quickSend`, `request`, `lastControls`.
- Produces (app.js): `state.writer: { type: string, index: number, host: "row" | "panel" } | null`; `openWriter(type, index, host)`, `closeWriter()`, `placeWriter()`, `renderWriter()`, `writerPending(key) -> boolean`. Task 3 calls `openWriter(type, index, "panel")`.
- Produces (markup): `<form id="writer" class="writer" autocomplete="off">` with `#writer-title`, `#writer-quick`, the existing field groups and ids (`crob-fields`, `analog-fields`, `octet-fields`, `control-code`, `control-on-time`, `control-off-time`, `control-count`, `control-value`, `control-variation`, `control-text`, `control-mode`, `control-sbo`, `control-send`), `<details id="writer-more">`, `#writer-outcome`.

Layout of `#writer`:
- Header `#writer-title`: `` `${KIND_LABELS[kind]} ${index}` `` plus the profile name, or "not in profile" in the `.extra` style when a profile is loaded and lacks the point (today's `renderControlPoint` logic).
- Binary output: `#writer-quick` holds one button per `quickOperations(...)` code, sending through `quickSend`. `<details id="writer-more"><summary>More options</summary>` holds operation select, on/off ms, count, select before operate, and `#control-send` ("Send"), which sends the selected operation.
- Analog output: value box and `#control-send` ("Send") outside More options; More options holds "Sent as" and select before operate.
- Octet string: text box and `#control-send` ("Write"); no More options, no mode.
- When `quickMode` is fixed by the profile (one allowed mode), hide `#control-mode`.
- `#writer-outcome`: "Running…" if `writerPending(key)`; else for `state.lastControls[key]`: `✓`/`✗`, `outcomeText`, time, frame links (reuse `frameLink`); empty when none. Failed in the error colour.
- `writer-more` is not a `details.menu`, so `closeMenus` leaves it alone.

- [ ] **Step 1: Write the failing structural tests** (replace `test_output_rows_get_operate_buttons_that_do_not_pick_the_row`, `test_inactive_control_fields_are_disabled`; edit `test_every_element_the_script_looks_up_exists` to want `"writer"` instead of `"control-form"`)

```python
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
    assert "writerPending(" in body and "outcomeText(" in body and "frameLink(" in body
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/unit/web/test_ui.py -v`
Expected: the new tests FAIL.

- [ ] **Step 3: Markup and CSS**

In `index.html`: points header becomes Index, Name, Value, Scaled, `<th class="op-col">Write</th>`, Units, Flags, Time, Source, Object. Move the field groups out of `#control-form` into `#writer` as laid out above; delete `#control-form`, the kind radios, `#control-index` and `#control-point`. Park `#writer` hidden inside `#control-body` so it exists at load. In `style.css`: drop `.last-control` and `.ops` rules; keep `.no-ops .op-col`; add `.writer-row td` (no row hover, a framed box spanning the table width, wraps instead of `nowrap`), `.writer` flex-wrap layout reusing today's `.control-form` field styles, and `.op-col .mark.failed` in the error colour.

- [ ] **Step 4: Script**

- `pointRow`: for an output type, the Write cell holds one button "Write…" (`disabled` offline) plus a `<span class="mark">` of `✓`/`✗` from `state.lastControls[k]` with title `` `${clock(time,false)} ${commandText} (${modeText}): ${outcomeText}` ``; its click is `operate(() => openWriter(type, index, "row"))`. A second click on the open point's button closes the box. Drop `lastControlCell`, `openControlForm`, `FIRST_FIELDS`, `setControlTarget`, `renderControlPoint`, `showControlFields` (their work moves to `renderWriter`).
- `openWriter`: set `state.writer`, fill `#control-value` with `initialValue(state.points.get(key))` for an analog, close `#writer-more`, `renderWriter()`, `placeWriter()`, focus the first quick button / value / text field.
- `placeWriter`: host "row": find the row by `data-key`; none → `closeWriter()`; else insert (or move) a `tr.writer-row` after it with one `td` whose `colSpan` is the header cell count, and append `#writer` to it. Host "panel": append `#writer` to `#other-writer`. Remove any stale `tr.writer-row`.
- `closeWriter`: `state.writer = null`, park `#writer` hidden back in `#control-body`, remove `tr.writer-row`, return focus to the row's Write… button if it had focus inside the box.
- `writerPending(key)`: any `state.pending` value with `op && op.key === key`. Give analog and octet sends an `op: { key, code: "set" | "write" }` too.
- Submit handler on `#writer`: kind and index from `state.writer`; mode from `quickMode(point, $("control-sbo").checked)`.
- `finishRequest` and `renderControls`: also `renderWriter()` when the finished `op.key` (or any result) belongs to `state.writer`; `finishRequest` redraws the row on any output tab, not only binary.
- Points keydown: return early when `event.target.closest("#writer")`.
- Escape (the document handler) and a document click outside `#writer` and outside `.op-col` buttons call `closeWriter()` when the host is "row".
- Point tab switch calls `closeWriter()` for a "row" host; filter and search are handled by `placeWriter` finding no row.
- `pickPoint`: drop the `setControlTarget` line; keep the "stay on Control" rule.

- [ ] **Step 5: Run to verify they pass**

Run: `uv run pytest tests/unit/web/test_ui.py tests/unit/web/test_controls.py -v`
Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add src/dnp3/web/static/index.html src/dnp3/web/static/style.css src/dnp3/web/static/app.js tests/unit/web/test_ui.py
git commit -m "feat: write to a web master output from a box under its row"
```

---

### Task 3: "Write to another point" in the Control tab, and the history count label

**Files:**
- Modify: `src/dnp3/web/static/index.html`, `src/dnp3/web/static/style.css`, `src/dnp3/web/static/app.js`
- Test: `tests/unit/web/test_ui.py`

**Interfaces:**
- Consumes: `openWriter(type, index, "panel")` (Task 2).
- Produces (markup): `<form id="other-point">` with `<select id="other-type">` (`binary_output` "Binary out", `analog_output` "Analog out", `octet_string` "Octet string"), `<input id="other-index" type="number" min="0" max="65535" required class="num5">`, submit "Open"; `<div id="other-writer">` under it, above the control log.

- [ ] **Step 1: Write the failing tests** (rewrite `test_control_form_and_log_sit_in_the_control_tab` to list `other-point`, `other-writer` instead of `control-form`)

```python
def test_another_point_opens_the_writer_in_the_control_tab() -> None:
    index = read("index.html")
    body = index[index.index('id="control-body"') : index.index('id="history-body"')]
    assert body.index('id="other-point"') < body.index('id="other-writer"') < body.index('id="control-rows"')
    assert re.search(r'id="other-index"[^>]*max="65535"', body)
    assert "Write to another point" in body
    script = read("app.js")
    assert 'openWriter(' in script and '"panel"' in script


def test_history_count_names_what_it_counts() -> None:
    assert "reports of this point" in function_body(read("app.js"), "renderHistory")
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/unit/web/test_ui.py -v`
Expected: the two new tests FAIL.

- [ ] **Step 3: Implement**

Submit of `#other-point` calls `openWriter($("other-type").value, Number($("other-index").value), "panel")`. A "panel" box closes on Escape, on its own close button (`×` in `#writer-title`'s row; also shown for "row" hosts), or when another box opens; not on outside clicks. History count text: `` `${n} reports of this point` ``.

- [ ] **Step 4: Run to verify they pass**

Run: `uv run pytest tests/unit/web/test_ui.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add src/dnp3/web/static/index.html src/dnp3/web/static/style.css src/dnp3/web/static/app.js tests/unit/web/test_ui.py
git commit -m "feat: open the web master's writer for any output index from the Control tab"
```

---

### Task 4: User guide, browser check and full verification

**Files:**
- Modify: `docs/web-master.md` (Points paragraph on clicking outputs; Profile paragraph on "fills in the control form"; the whole Controls section)

- [ ] **Step 1: Update the guide**

Replace the "From the row" and "Control tab" parts: the Write… column and its ✓/✗ mark, the box and what it holds per type, More options, Enter sends and Escape/outside click closes, the box stays open after a send, the outcome line, "Write to another point". Keep the text on how quick operations and the mode are chosen and on the 200-entry log. "Clear" now empties the marks instead of "Last control" cells. Drop "fills in the control form" from the Points and Profile paragraphs. History: "N reports of this point".

- [ ] **Step 2: Browser check**

Use the `run` skill to start `python -m dnp3.web` against the simulated outstation (`docker/web/compose.yaml`, or a local simulator) and check by hand, with a screenshot: no sideways scroll at 1280 px on Binary out and Analog out; Write… opens the box under the row; the analog value is prefilled; a latch and an analog set show Running… then ✓ and frame links; typing in the box survives a scan's redraw; Up/Down in the value box changes the number, not the selected row; Escape and an outside click close it; switching tab closes it; "Write to another point" opens it in the Control tab.
Expected: every check holds. Report any that don't, with the screenshot.

- [ ] **Step 3: Lint, types, format**

Run: `uv run ruff check src/ tests/ && uv run ruff format --check src/ tests/ && uv run mypy src/`
Expected: no errors.

- [ ] **Step 4: Full suite in WSL with coverage**

Delegate to the `haiku-runner` agent: in WSL Debian, from `/mnt/c/Users/Karl/Documents/python/dnp3py`, `UV_PROJECT_ENVIRONMENT=~/.venvs/dnp3py SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0 UV_LINK_MODE=copy ~/.local/bin/uv sync --python 3.14`, then `PYTHONPATH=$PWD/src ~/.venvs/dnp3py/bin/python -m pytest tests/ --cov=src/dnp3 --cov-fail-under=95`.
Expected: all pass, coverage ≥ 95%; report any skipped JS tests (Node missing on the WSL path).

- [ ] **Step 5: Commit**

```bash
git add docs/web-master.md
git commit -m "docs: describe writing to a web master output from its row"
```
