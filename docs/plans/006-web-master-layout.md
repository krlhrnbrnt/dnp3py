# Web master: one bottom panel, controls from the point rows

Status: design, awaiting approval. Date: 2026-12-21.

## Intent

The web master's workspace has grown three stacked bands: the points (with a
fixed 320px control column beside them), the history of the selected point,
and the frame log. Each band has its own header and resize divider, so with
both lower bands open the page looks like two tools fighting for height and
the points table is squeezed. The control column takes the same width on
every tab, including input tabs where no control can be sent.

This change gives the workspace one points table at full width over one
tabbed bottom panel, and moves controls onto the output point rows, with a log
of every control sent. It is the layout pattern of Wireshark and IDE-style
tools (main view over a tabbed panel), and the control pattern of desktop
DNP3 master simulators (operate starting from the point).

Mockups (static, not interactive): https://claude.ai/artifact/RD69WU1N8NuotMy3gCr54H,
artboards "A: one tabbed bottom panel", "A2: Control as a tab in the bottom
panel" and "A3: operate from the row". The design below combines A3's row
buttons with A2's Control tab and log; where the mockups and this document
differ, this document wins.

Success: points get the full width and every pixel of height the panel does
not take; operating an output is one click from its row; every control sent,
and its result, is listed in one place that survives a page reload.

## Goals

1. **One bottom panel** with tabs **Frames**, **History** and **Control**,
   under one divider and one header row. The points table above it is full
   width.
2. **Row buttons on output tabs.** Binary output rows get quick operate
   buttons; analog output and octet string rows get a "Set…" button. Rows
   show their last control result.
3. **A Control tab** holding the control form (one line) and a log of every
   control sent: time, point, command, mode, result and the frames involved.
4. **The control log is kept by the server**, so it survives a reload and is
   the same in every open tab.
5. **Quick buttons follow the device profile** when it lists a point's
   supported control operations.

## Non-goals

- Mixing control entries into a point's History (mockup A3 showed it). The
  Control log covers this; it may be a follow-up.
- A popover or dialog for the control form. There is one form, in the Control
  tab.
- A confirmation prompt on quick buttons. Select-before-operate is the
  protocol's safety step, and this is a test bench, not an operator HMI.
- Multi-point controls (one request operating several indexes).
- Changes to how a control is sent (the `command` websocket message and
  `Session` control code paths stay as they are, apart from recording the
  log).

## Anti-goals

- Quick buttons that send an operation the loaded profile says the point does
  not support.
- Losing the ability to control an index the outstation has not reported:
  the Control tab form takes any index.
- Losing frame log behaviour that exists today (pause, filter, direction
  filter, clear, export, collapse, decode and hex panes, keep-newest-in-view).

## Constraints

- No build step: plain `index.html`, `style.css`, `app.js` (ES module) and
  `trend.js` under `src/dnp3/web/static/`, as today.
- The existing look stays: palette, fonts, button styles and the top bar are
  unchanged. Light and dark schemes both keep working.
- Tests in `tests/unit/web/test_ui.py` check the static files by string and
  regex; the ones tied to the old two-band layout are rewritten, not deleted
  without replacement.
- Python side keeps mypy strict, ruff, 95% coverage.
- `docs/web-master.md` (the user guide) is updated in the same change.

## Approaches considered

For where the control form goes once History and Frames share one panel:

1. **Narrow control column, output tabs only.** Same idea as today, 260px,
   hidden on input tabs. Keeps the form beside the points and Frames visible
   while sending. Still a permanent column on output tabs.
2. **Control as a bottom panel tab.** Points always full width; one-line form
   plus a log of all controls. You cannot watch Frames while on the tab.
3. **Operate from the row.** Quick buttons on each output row plus a form for
   the rest. Matches desktop DNP3 master simulators (right-click a point to
   open a command dialog). Needs somewhere to put the full form and results.

Chosen: **3's row buttons with 2's tab**. The row buttons cover the common
case in one click without leaving Frames; the Control tab holds the full form
(for pulse timing, analog values, text, or an index not in the list) and the
log, which also answers "where do results go" for the row buttons.

## Design

### Layout

```
┌ top bar (unchanged) ─────────────────────────────────────────┐
├ [BI] [BO] [AI] [AO] ...                   search ────────────┤
│ points table, full width                                     │
│   output rows: … | Last control | [Latch on][Latch off][…]   │
├═════════════════════ one divider ════════════════════════════┤
│ [Frames 519] [History · BO 0 Breaker 52A ×] [Control]  tools ˅│
│ body of the active tab                                       │
└──────────────────────────────────────────────────────────────┘
```

- The control column (`section.control`) and the separate history band and
  its divider are removed. The workspace is: points, one divider, the panel.
- The panel header holds the tab buttons on the left, then the active tab's
  own tools (Frames: direction filter, summary filter, Pause, Clear, Export;
  History: Table/Trend switch, deadband and legend in trend view, report
  count, CSV; Control: Clear), then the collapse chevron at the far right.
- **One height** for the panel, set by the divider (drag or arrow keys as
  today) and the same for all tabs. The points keep their minimum height as
  today.
- **Collapse** works as today's frame log collapse, for the whole panel:
  only the header row stays, the divider hides. Collapsed state stays in
  `localStorage`.
- The **active tab** is remembered in `localStorage`. History is only
  offered while a point is picked; if the remembered tab is History and no
  point is picked, Frames is shown.
- Frame rows keep arriving while another tab is showing; returning to Frames
  lands on the newest unless paused, like expanding the collapsed log today.

### Tab behaviour

- **Frames**: today's frame log, unchanged inside.
- **History**: today's history (table and trend), unchanged inside. Its tab
  label names the point (`History · BO 0 Breaker 52A`) and has a × that
  closes the history and returns to Frames.
- **Picking a point** (click or arrow keys on the points table) opens its
  history and switches to the History tab, **except when the Control tab is
  active**: then the history is updated but the tab stays on Control. This
  keeps the user on Control while picking several points to operate.
- Picking a point keeps doing what it does today besides opening history: on
  an output point it fills the Control form's output type and index, and it
  selects the point's latest frame in the frame log, silently, so that frame
  is selected when Frames is next shown. (Designer's call.)
- **Picking a point does not expand a collapsed panel**; the row highlight is
  the only visible effect. Collapsing is the user hiding the panel, and
  stepping through points with the arrow keys must not keep popping it open.
  Actions that only make sense with the panel visible do expand it: "…",
  "Set…", clicking a frame number, and clicking a panel tab. (Designer's
  call.)
- **A frame number** in the History table, the trend tooltip, or the Control
  log switches to Frames and selects that frame, as clicking a History row
  does today.

### Row buttons (output tabs only)

Shown in a right-aligned "Operate" column on the Binary outputs, Analog
outputs and Octet strings tabs, beside a "Last control" column. Input tabs
have neither column.

- **Binary outputs**: one quick button per operation (rules below) plus "…".
  A quick button sends the control immediately.
- **Analog outputs, octet strings**: a single "Set…" button.
- **"…" and "Set…"** switch the panel to the Control tab, set the form's
  output type and index to that point, and focus the first field the user
  will change (Operation, Value or Text).
- **Clicking a row button does not pick the row**: the selected point and
  the active tab do not change. The result shows in the row's Last control
  cell and in the Control log.
- Row buttons are disabled while the link is not online, like the form's
  Send button today.

**Which quick buttons a binary output gets:**

1. When a profile is loaded and the point's profile entry lists supported
   control operations: one button per supported operation, in this order:
   Latch on, Latch off, Pulse on, Pulse off, Close, Trip. (Labels as in the
   form's Operation list.)
2. Otherwise: two buttons repeating the **last two different operations**
   sent to that point (most recent first). With fewer than two sent, fill
   from Latch on, Latch off. The memory is per outstation (host, port,
   address) and point index, kept in the page's `localStorage`, and
   survives reloads. (Designer's call, matching the control log.)

**Fields a quick button sends**: the operation from the button; on time, off
time and count from the Control tab form's current values (they matter for
pulses); the mode by these rules:

- the point's profile entry says only select-before-operate is supported:
  select-before-operate;
- it says only direct operate is supported: direct operate;
- otherwise: the form's "Select before operate" checkbox.

### Control tab

- **Form**, laid out on one line that wraps on narrow windows: output type
  (Binary / Analog / Octet string), Index, then the type's fields as today
  (Operation, On ms, Off ms, Count; or Value and Sent as; or Text), the
  "Select before operate" checkbox (hidden for octet strings, as today), and
  Send. Validation and the `command` message are as today.
- **Log** below the form, newest first, columns: Sent (time), Point (type
  abbreviation, index, profile name if any), Command (operation and its
  parameters, analog value and variation, or text), Mode (select/operate,
  direct, write), Result (per point status as today's results list, or the
  error), Frames (a range such as `514–517`, each number clickable to Frames).
  Failed results are styled as failures, as in today's results list.
- **Clear** in the panel header clears the log for every open tab (server
  side), like the frame log's Clear.

### Server: the control log

- The server keeps the last **200** control results in memory, oldest
  dropped first. It is not persisted to disk; a container restart empties it.
- Each entry is today's `command_result` payload (time, request, per-point
  results, error) plus `frames`: the number of the first frame logged for
  the control and the number of the last frame logged before its result was
  known. If no frame was logged (for example the link dropped before
  sending), `frames` is null.
  - The range is "frames logged while the control ran"; another request
    interleaved on the link (a scan) can fall inside it. That is accepted:
    the range is a pointer into the log, not a claim that every frame in it
    belongs to the control.
  - For an octet string write, the range ends at the write's response; the
    read-back that follows is not included.
- The websocket **snapshot** sent on connect includes the log. Each new
  result is broadcast as today (`command_result`, now with `frames`).
- A new client message (for example `control_log_clear`) clears it and
  broadcasts that it was cleared.
- Each entry also records **which outstation** it was sent to: link host,
  port and outstation address. The log shows entries for every outstation
  (the Point column names a different outstation's entries with that
  outstation, e.g. `BO 0 @ 10.0.0.21:20000/10`), so switching devices does
  not erase what was tested. (Designer's call.)
- **Last control** cells are derived in the page from the log: the newest
  entry for that point type and index **sent to the currently configured
  outstation**. Clearing the log empties them. A reconnect to the same
  outstation (including automatic reconnect) keeps them. (Designer's call.)

### Profile: supported control operations

In schema 2.11, a binary output point lists its supported operations as
child elements of `supportedControlOperations`, present when supported:

```xml
<binaryOutput>
  ...
  <supportedControlOperations>
    <supportLatchOn />
    <supportLatchOff />
  </supportedControlOperations>
</binaryOutput>
```

- Read, from a binary output point's `supportedControlOperations` child:
  `supportLatchOn`, `supportLatchOff`, `supportPulseOn`, `supportPulseOff`,
  `supportTrip`, `supportClose` (operations) and `supportSelectOperate`,
  `supportDirectOperate` (modes). An element counts as supported when
  present, unless its text is `false` or `0` (case-insensitive). Other
  children are ignored.
- `ProfilePoint` gains the supported operations and supported modes (empty
  when the point has no `supportedControlOperations`, or none of the known
  children). They go through `profile_to_dict` / `profile_from_dict` and the
  saved profile JSON; a saved profile written before this change (no such
  keys) loads with them empty.
- An empty operation set means "unknown", not "none": the quick buttons fall
  back to the last-sent rule. Same for modes: an empty set, or both modes
  present, means the checkbox decides.
- The profile sent to the page includes the new fields, so the page decides
  the buttons.
- `tests/unit/web/test_profile.py::test_nested_names_are_not_point_fields`
  uses an invented `<name>pulse</name>` child; it is updated to the real
  shape.

## Left to the builder

- Element ids, CSS class names, and how `app.js` is split into functions.
- Exact names and shapes of the new websocket messages and snapshot key.
- How the session or server learns the first and last frame numbers of a
  control (the frame log already numbers entries and exposes the last
  received number).
- Column widths, the narrow-window (≤900px) layout, and the visual detail of
  the row buttons, within the existing styles and the mockups' look.
