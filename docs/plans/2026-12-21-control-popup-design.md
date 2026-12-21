# Web master: write to a point from its row

## Why

Writing to an output point is one action: pick the point, write a value or operation, and see whether it
worked. Today that action is spread across three places: quick buttons in the last column of the points
table (off-screen at normal widths), a form in the bottom panel that still asks for output type and index
after a point is picked, and results in a "Last control" column and the bottom log. It feels awkward, and
the table scrolls sideways.

## Goals

- One place to write to a point: a popup under its row, holding only that point's fields, already filled in.
- The result shows where the user is already looking, in the popup and the row.
- No sideways scrolling to reach the control.
- The history count says what it counts.

## Non-goals

- No change to what the server sends or how commands run.
- No inline spreadsheet-style value editing.

## Approaches

- **A, picked:** a popup anchored to the row. It is the only option that keeps the result next to the value.
- B: keep the bottom form, driven by the selected point. Less change, but the eyes still move between the table and the panel.
- C: edit the value cell in place. Fastest for analogs, but binary operations, pulse timing and select-before-operate have no place in it.

## Design

- **Column.** Binary output, analog output and octet string rows get a **Write…** button in a column right
  after Value (after Scaled when shown). The Operate and Last control columns go away. The button carries a
  small mark for the last control's outcome (✓ or ✗), and its tooltip gives the details.
- **Popup.** Write… opens a box directly under the row. Only one box is open at a time. Escape or clicking
  outside closes it, and Enter sends. The header names the point: type, index and profile name.
  - Binary output: buttons for the quick operations (the profile's list, or the two used most recently, as
    today). **More options** shows the operation select, on and off times, count, and select-before-operate.
  - Analog output: a value box (prefilled with the current value) and Send. More options shows "sent as"
    and select-before-operate.
  - Octet string: a text box and Write.
  - The profile still fixes the mode when it allows only one.
  - Below the fields, the outcome of the newest control to this point: running, success, or the failure
    status, with links to its frames. The box stays open after a send, so the user can repeat or try another value.
- **Bottom panel Control tab.** Keeps the log of sent controls and Clear. The old form is replaced by a
  one-line "Write to another point" (type, index, Open). It opens the same box for a point the table
  doesn't list, shown at the top of the Control tab.
- **History count.** "N reports" becomes "N reports of this point". It still shows only on the History tab.

## Left to the builder

- Exact popup styling, positioning when the row is near the bottom of the scroll area, and focus handling
  (focus the first field on open, then return focus to Write… on close).
- Pulse timing and mode settings may be remembered per browser, as the form does today.
- Update `docs/web-master.md` to match.
