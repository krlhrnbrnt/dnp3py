# Web master: write an octet string, implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The web master's control panel can WRITE a text octet string (g110) to one index and shows what the outstation stored.

**Architecture:** `ControlRequest` gains kind `"octet_string"` and a `text` field. `Session.operate` sends it with `MasterRunner.write_octet_string`, reports a result row, then reads the point back (g110v0, that one index). The server validates the `command` message; the page adds a third type to the control form.

**Tech Stack:** Python 3.11+, asyncio, aiohttp, plain JS/HTML.

**Spec:** `docs/plans/005-web-master.md`, section "Writing an octet string".

## Global Constraints

- Text is printable ASCII only (`str.isascii()` and `str.isprintable()`), 1 to 255 characters. Page and server both enforce it.
- g110 is set with a plain WRITE; the mode choice (select/operate, direct) is hidden for octet strings. The server stores `mode="direct"` for them and nothing reads it.
- After a successful write, read back g110 variation 0 over start-stop `index..index`.
- No mention of plans in code, comments, tests or commit messages. `uv run ruff check`, `ruff format --check`, `mypy src/` clean; coverage stays ≥ 95%.

## Review Focus

- Outstation rejects the WRITE (IIN2 bits set): the result row carries the error and no read-back is sent. Test in Task 1.
- Write succeeds but the read-back times out: the success row stays as emitted; the read-back error reaches the page as an `error` message. Test in Task 1.
- Text with non-ASCII or control characters (`"café"`, `"a\nb"`), empty, or 256 characters sent straight to the websocket: refused with an `error`, nothing sent. Test in Task 2.
- `text` missing or not a string in the message: refused. Test in Task 2.
- Clicking an octet string row with the profile loaded but not yet reported: fills the form (same path as outputs). Covered by `pickPoint` change in Task 3, checked by hand.

---

### Task 1: Session writes an octet string and reads it back

**Files:**
- Modify: `src/dnp3/web/session.py` (`ControlRequest`, `Session.operate`)
- Test: `tests/unit/web/test_session.py`

**Interfaces:**
- Produces: `ControlRequest(kind: Literal["crob", "analog", "octet_string"], ..., text: str = "")`. `Session.operate(request)` with kind `"octet_string"` returns `CommandResultRow(points=((index, "SUCCESS", "SUCCESS"),))` on success.

- [ ] **Step 1: Write the failing tests** in `tests/unit/web/test_session.py`

```python
async def test_octet_string_write_then_read_back(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 2)
    row = await session.operate(ControlRequest(kind="octet_string", index=3, mode="direct", text="MyStation"))
    requests = await responder
    assert [FunctionCode(r[1]) for r in requests] == [FunctionCode.WRITE, FunctionCode.READ]
    assert b"MyStation" in requests[0]
    assert requests[1][2:4] == bytes([110, 0])  # g110v0
    assert row.points == ((3, "SUCCESS", "SUCCESS"),) and row.error is None
    assert rig.commands == [row]


async def test_rejected_octet_string_write_reports_error_and_skips_read(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1, {FunctionCode.WRITE: null_reply(IIN.PARAMETER_ERROR)})
    with pytest.raises(RequestRejectedError):
        await session.operate(ControlRequest(kind="octet_string", index=3, mode="direct", text="x"))
    await responder
    assert rig.commands[-1].error


async def test_octet_string_read_back_timeout_keeps_success_row(rig: Rig) -> None:
    session = await rig.connect()
    responder = answer_requests(rig.peer, 1)  # answers the WRITE only
    with pytest.raises(Exception, match=r"(?i)timeout|response"):
        await session.operate(ControlRequest(kind="octet_string", index=3, mode="direct", text="x"))
    await responder
    assert [row.error for row in rig.commands] == [None]
```

Use the IIN member name `IIN` actually defines for "parameter error" (IIN2.2); check `dnp3.core.flags`.

- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_session.py -k octet -v`. Expected: FAIL (`kind="octet_string"` not handled; the WRITE path does not exist).

- [ ] **Step 3: Implement** in `session.py`:
  - `ControlRequest.kind` adds `"octet_string"`; add `text: str = ""`. Docstring: "A control from the page: a CROB, an analog output value, or an octet string to WRITE."
  - In `operate`, before building controls: for `"octet_string"`, `await self._call(f"write g110 index {i}", lambda r: r.write_octet_string(i, request.text.encode("ascii")))`, then emit and return the row `((index, "SUCCESS", "SUCCESS"),)`. The `except` that emits the error row must cover the write, not the read-back: emit the success row, then call `await self.range_read(110, 0, index, index)` outside that `try`. Comment why: a WRITE response carries no value, so the stored string is read back.
  - `CommandResultRow` docstring: an octet string write reports one point with state and status `SUCCESS`.

- [ ] **Step 4: Run** `uv run pytest tests/unit/web/test_session.py -v`. Expected: all PASS.

- [ ] **Step 5: Commit** `feat: write an octet string from the web master session`

### Task 2: Server accepts and validates an octet string command

**Files:**
- Modify: `src/dnp3/web/server.py` (`control_from_message`)
- Test: `tests/unit/web/test_server.py`

**Interfaces:**
- Consumes: `ControlRequest(kind="octet_string", index=..., mode="direct", text=...)` from Task 1.
- Produces: websocket message `{"type": "command", "kind": "octet_string", "index": int, "text": str}`; `mode` is optional and ignored. `command_result.result.request` carries `"text"` (via `asdict`).

- [ ] **Step 1: Write the failing tests**
  - Add to the `test_bad_message_gets_error_and_socket_stays_open` parameters:
    ```python
    {"type": "command", "kind": "octet_string", "index": 1},
    {"type": "command", "kind": "octet_string", "index": 1, "text": 5},
    {"type": "command", "kind": "octet_string", "index": 1, "text": ""},
    {"type": "command", "kind": "octet_string", "index": 1, "text": "x" * 256},
    {"type": "command", "kind": "octet_string", "index": 1, "text": "café"},
    {"type": "command", "kind": "octet_string", "index": 1, "text": "a\nb"},
    ```
  - Unit tests of `control_from_message` directly:
    ```python
    def test_octet_string_command_parsed() -> None:
        request = control_from_message({"kind": "octet_string", "index": 7, "text": "MyStation"})
        assert (request.kind, request.index, request.text, request.mode) == ("octet_string", 7, "MyStation", "direct")

    def test_octet_string_of_255_characters_accepted() -> None:
        assert len(control_from_message({"kind": "octet_string", "index": 0, "text": "x" * 255}).text) == 255
    ```

- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_server.py -v`. Expected: the new cases FAIL (`kind must be one of crob, analog`, but the bad-message cases already pass for that reason; the two parse tests fail).

- [ ] **Step 3: Implement** in `control_from_message`: kinds `("crob", "analog", "octet_string")`; for `"octet_string"` read `text`, raise `MessageError("text must be 1 to 255 printable ASCII characters")` unless it is a `str` with `1 <= len <= 255`, `isascii()` and `isprintable()`; read `mode` only for the other kinds. Name the 255 limit with the constant the master already uses (`OCTET_STRING_MAX_LENGTH`) if importable, else a module constant.

- [ ] **Step 4: Run** `uv run pytest tests/unit/web -v`. Expected: all PASS.

- [ ] **Step 5: Commit** `feat: accept octet string writes over the web master websocket`

### Task 3: Control panel octet string type

**Files:**
- Modify: `src/dnp3/web/static/index.html`, `src/dnp3/web/static/app.js`, `docs/web-master.md`
- Test: `tests/unit/web/test_ui.py`

**Interfaces:**
- Consumes: the websocket message from Task 2.

- [ ] **Step 1: Write the failing test**

```python
def test_octet_string_control_present() -> None:
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'name="kind" value="octet_string"' in index
    assert re.search(r'id="control-text"[^>]*maxlength="255"', index)
    assert re.search(r'id="control-text"[^>]*pattern="\[ -~\]\+"', index)
    assert 'id="control-mode"' in index
```

- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_ui.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement**
  - `index.html`: third radio "Octet string" (`value="octet_string"`); `<div id="octet-fields" class="fields" hidden>` with `<label>Text <input id="control-text" type="text" maxlength="255" pattern="[ -~]+" title="1 to 255 printable ASCII characters"></label>`; give the mode radiogroup `id="control-mode"`; give the submit button `id="control-send"`.
  - `app.js` `showControlFields`: show `octet-fields` for `octet_string`, hide `control-mode`, set `control-text.required` only for `octet_string` (a hidden required field would block other submits), button label "Write" for octet strings, "Send control" otherwise.
  - Submit: for `octet_string` send `{type, kind, index, text}`.
  - `describeRequest`: `OS ${index} = "${text}" (write)`.
  - `pickPoint`: `octet_string` rows select that type and fill the index, like outputs.
  - `docs/web-master.md`: Controls paragraph adds "or a WRITE of a text octet string (printable ASCII, 1 to 255 characters), after which the point is read back"; Points paragraph: clicking an octet string also fills in the control form; mention printable octet strings show as quoted text, others as hex.

- [ ] **Step 4: Run** `uv run pytest tests/unit/web -v`, `uv run ruff check src/ tests/`, `uv run ruff format --check src/ tests/`, `uv run mypy src/`. Expected: all pass. Then run the web master against the outstation simulator and check by hand: write "MyStation", see the success row and the table showing `"MyStation"`; typing "café" is refused by the browser.

- [ ] **Step 5: Commit** `feat: write an octet string from the web master control panel`
