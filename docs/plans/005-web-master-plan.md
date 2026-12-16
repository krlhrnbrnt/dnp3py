# Web Master Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A browser GUI for dnp3py's master, served from a Docker container, for exploratory testing of one outstation over TCP or UDP: scans, manual reads, controls, live points and a Wireshark-style frame log.

**Architecture:** A new package `dnp3.web` (optional extra `dnp3py[web]`) wraps a `MasterRunner` in a `Session` that owns the connect/startup/close lifecycle, a scan scheduler and an idle unsolicited listener. A `TapChannel` around the real TCP/UDP channel records every wire frame into a ring-buffer log. An aiohttp server pushes state to the browser over one websocket and takes actions back; the browser side is static HTML/JS/CSS.

**Tech Stack:** Python 3.11-3.14, asyncio, aiohttp, plain JavaScript, Docker.

**Spec:** `docs/plans/005-web-master.md`. Read it first; this plan argues from it.

## Global Constraints

- Core package keeps `dependencies = []`. aiohttp only via `[project.optional-dependencies] web` and the `dev` group.
- No edits to `src/dnp3/master/`, `src/dnp3/transport_io/`, `src/dnp3/outstation/` or any other existing library module. Use public APIs; a private helper needed from a library module is re-implemented in `dnp3.web`.
- mypy strict, ruff, 120 columns, double quotes, coverage >= 95% over `src/dnp3` (includes `dnp3.web`).
- TDD: failing test, then code. Commit per task step pair with conventional commits.
- Code, comments, tests and commit messages never mention this plan or the design doc.
- Comments state the why; cite IEEE 1815-2012 sections for protocol rules.
- Tests that open real TCP or UDP sockets must be run in WSL Debian (`wsl -d Debian`, then `uv run pytest ...` from the repo's `/mnt/c/...` path); some socket tests hang on Windows. Pure unit tests run anywhere.
- Web server defaults: `0.0.0.0:8080`, data dir `/data` in Docker, `./dnp3-web-data` otherwise, `--max-frames 50000`.
- No authentication. No automatic reconnect. No automatic IIN reactions (see Task 9).

## Review Focus

1. **The outstation dies mid-session** (TCP reset, process killed while a scan or control is waiting): the page goes offline with the error, waiting controls fail at once and are never sent after the next Connect. Pinned in Task 9.
2. **Garbage on the wire** (bytes before a frame, a frame with a bad CRC, a frame split across reads, two frames in one read): every byte shows up in the log as a frame or a junk row; nothing raises out of the tap and the master sees the same bytes. Pinned in Task 2.
3. **A browser sends a bad message** (unknown type, missing field, port 70000, link address 65520, interval 0, non-JSON): the server answers with an `error` message and the socket stays open. Pinned in Task 10.
4. **Unsolicited responses while idle or during a scan**: they reach the points table and the log, and the master confirms them. Pinned in Task 9.
5. **A bad settings file** (corrupt JSON, missing keys, values out of range): the server starts with defaults, reports a warning in the log, and the next save overwrites the file. Pinned in Task 6.

---

## File map

| File | Responsibility |
|---|---|
| `src/dnp3/web/__init__.py` | Import guard naming the `web` extra; public names. |
| `src/dnp3/web/frames.py` | `Direction`, `RawFrame`, `FrameSplitter`, `TapChannel`. |
| `src/dnp3/web/decode.py` | `TreeNode`, `FrameDecode`, `FragmentDecoder`: summary and decode tree per frame. |
| `src/dnp3/web/framelog.py` | `LogEntry`, `FrameLog` ring buffer with numbering and subscribers. |
| `src/dnp3/web/export.py` | `Endpoints`, `to_text()`, `to_pcap()`. |
| `src/dnp3/web/settings.py` | Settings dataclasses, validation, JSON load/save. |
| `src/dnp3/web/points.py` | `PointRow`, `PointStore` (an SOE handler). |
| `src/dnp3/web/scans.py` | `ScanState`, `ScanScheduler`. |
| `src/dnp3/web/session.py` | `Session`: connection lifecycle, actions, controls, failure handling. |
| `src/dnp3/web/server.py` | aiohttp app, websocket protocol, downloads. |
| `src/dnp3/web/__main__.py` | CLI `python -m dnp3.web`. |
| `src/dnp3/web/static/` | `index.html`, `app.js`, `style.css`. |
| `docker/web/Dockerfile`, `docker/web/compose.yaml` | Image and sample setup. |
| `docs/web-master.md` | User guide (linked from README). |
| `tests/unit/web/` | Unit tests, one file per module. |
| `tests/integration/test_web_master_e2e.py` | Server + session against a live dnp3py `Outstation` over TCP. |

---

### Task 1: Package skeleton and the `web` extra

**Files:**
- Modify: `pyproject.toml` (add `[project.optional-dependencies] web = ["aiohttp>=3.9"]`; add `"aiohttp>=3.9"` to the `dev` group)
- Modify: `uv.lock` (`uv lock`)
- Modify: `.pre-commit-config.yaml` (mypy hook `additional_dependencies: ["aiohttp>=3.9"]`)
- Create: `src/dnp3/web/__init__.py`
- Test: `tests/unit/web/__init__.py`, `tests/unit/web/test_import.py`

**Interfaces:**
- Produces: package `dnp3.web`; `dnp3.web.MISSING_EXTRA_MESSAGE: str`.

- [ ] **Step 1: Write the failing test**

```python
def test_import_without_aiohttp_names_the_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "aiohttp", None)
    sys.modules.pop("dnp3.web", None)
    with pytest.raises(ImportError, match=r"dnp3py\[web\]"):
        importlib.import_module("dnp3.web")

def test_core_has_no_dependencies():
    meta = tomllib.loads(Path("pyproject.toml").read_text())
    assert meta["project"]["dependencies"] == []
    assert any(d.startswith("aiohttp") for d in meta["project"]["optional-dependencies"]["web"])
```
(Restore `sys.modules["dnp3.web"]` after the first test.)

- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_import.py -v`. Expected: FAIL (no module `dnp3.web`).
- [ ] **Step 3: Implement.** `__init__.py` does `import aiohttp` in a try; on `ImportError` raise `ImportError(MISSING_EXTRA_MESSAGE)` with text `"dnp3.web needs the web extra: pip install 'dnp3py[web]'"`. Edit pyproject, pre-commit, run `uv lock` and `uv sync`.
- [ ] **Step 4: Run** the test, `uv run mypy src/`, `uv run ruff check src tests`. Expected: PASS, clean.
- [ ] **Step 5: Commit** `chore: add the web extra and the dnp3.web package`.

---

### Task 2: Frame splitter and tap channel

**Files:**
- Create: `src/dnp3/web/frames.py`
- Test: `tests/unit/web/test_frames.py`

**Interfaces:**
- Produces:
  - `class Direction(StrEnum): TX = "TX"; RX = "RX"`
  - `@dataclass(frozen=True) class RawFrame: direction: Direction; data: bytes; time: float; frame: DataLinkFrame | None; error: str | None` (`frame` is None and `error` set for junk or a frame that fails to decode; `data` is always the exact wire bytes)
  - `class FrameSplitter: __init__(self, direction: Direction); feed(self, data: bytes, time: float) -> list[RawFrame]; flush(self, time: float) -> list[RawFrame]; reset(self) -> None`
  - `class TapChannel: __init__(self, inner: Channel, sink: Callable[[RawFrame], None], clock: Callable[[], float] = time.time)`, implementing every member of the `Channel` protocol in `dnp3/transport_io/channel.py` by delegation, plus `local_address` and `remote_address` properties that return the inner channel's value or None.

Splitting rule (IEEE 1815-2012 9.2): find `05 64`; bytes before it become one junk `RawFrame` (`error="junk"`). With 10 header bytes buffered, length byte `L = buf[2]`; if `L < 5`, emit the two start bytes as junk and rescan. User data length `n = L - 5`; frame size `10 + n + 2 * ceil(n / 16)`. When that many bytes are buffered, cut them, try `DataLinkFrame.from_bytes`; on any exception emit with `frame=None, error=str(exc)`. Partial frames wait for the next `feed`. `flush` emits leftover bytes as junk. `TapChannel.open()` resets both splitters; `close()` flushes both into the sink. Tap `read`, `read_exactly` (RX) and `write`, `write_all` (TX, only the bytes actually written). A sink exception is logged and swallowed; it must never reach the master.

- [ ] **Step 1: Write the failing tests**

```python
def test_two_frames_in_one_read(): frames = splitter.feed(F1 + F2, 1.0); assert [f.data for f in frames] == [F1, F2]
def test_frame_split_across_reads(): assert splitter.feed(F1[:7], 1.0) == []; assert [f.data for f in splitter.feed(F1[7:], 2.0)] == [F1]
def test_junk_before_frame(): frames = splitter.feed(b"\x00\x01" + F1, 1.0); assert frames[0].error == "junk" and frames[0].data == b"\x00\x01"; assert frames[1].data == F1
def test_bad_crc_is_kept(): bad = F1[:-1] + bytes([F1[-1] ^ 0xFF]); [f] = splitter.feed(bad, 1.0); assert f.frame is None and f.error and f.data == bad
def test_flush_emits_leftover(): splitter.feed(F1[:5], 1.0); [f] = splitter.flush(2.0); assert f.data == F1[:5] and f.error == "junk"

@given(st.lists(frame_strategy, min_size=1, max_size=5), st.data())
def test_any_chunking_yields_same_frames(frames, data):  # concatenate, cut at drawn points, feed piecewise
    assert [f.data for f in collected] == frames

async def test_tap_records_both_directions_and_passes_bytes():
    a, b = create_channel_pair(); tap = TapChannel(a, seen.append); await tap.open(); await b.open()
    await tap.write(F1); assert await b.read(1024) == F1
    await b.write(F2); assert await tap.read(1024) == F2
    assert [(f.direction, f.data) for f in seen] == [(Direction.TX, F1), (Direction.RX, F2)]

async def test_sink_error_does_not_reach_caller(): ...  # sink raises; tap.write still returns len(F1)
```
`F1`, `F2` are built with `DataLinkFrame.build(...).to_bytes()` (one with empty user data, one with 40 bytes so it has CRC blocks). `frame_strategy` builds random valid frames the same way.

- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_frames.py -v`. Expected: FAIL (import error).
- [ ] **Step 3: Implement** `frames.py` per the interfaces above.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat: record every wire frame the master sends and receives`.

---

### Task 3: Frame decoder

**Files:**
- Create: `src/dnp3/web/decode.py`
- Test: `tests/unit/web/test_decode.py`

**Interfaces:**
- Consumes: `RawFrame`, `Direction` (Task 2).
- Produces:
  - `@dataclass(frozen=True) class TreeNode: label: str; children: tuple["TreeNode", ...] = ()`
  - `@dataclass(frozen=True) class FrameDecode: summary: str; tree: tuple[TreeNode, ...]; iin: IIN | None` (`iin` set only for an RX frame that completes a response fragment)
  - `class FragmentDecoder: __init__(self, direction: Direction); decode(self, raw: RawFrame) -> FrameDecode; reset(self) -> None`

Behavior: junk or bad frame -> summary `"junk, N bytes"` or `"bad frame: <error>"`, empty tree. Link-only frame -> summary is the link function name and addresses, for example `"RESET_LINK_STATES 1 -> 10"`; tree has one `Link:` node. A frame with user data: parse `TransportSegment.from_bytes(frame.user_data)`, feed a `Reassembler` per decoder; tree gets `Link:` and `Transport: FIR FIN seq N` nodes. When the reassembler returns a fragment: TX parses with `parse_request`, RX with `parse_response`; summary `"<FUNCTION> seq N[ IIN <names>] <obj> <obj> ..."` where each object is `gXvY [start-stop]` or `gXvY count N` (use `dnp3.master.trace.describe_object_block` for node labels); add an `App:` node with header fields (function, FIR/FIN/CON/UNS, seq, IIN names via `describe_iin`) and one child per object block. A non-final segment summary is `"segment N of fragment"`. Any parse exception becomes summary `"app parse error: <text>"` with the link and transport nodes kept. Unsolicited responses show `UNSOLICITED_RESPONSE` as the function.

- [ ] **Step 1: Write the failing tests**

```python
def test_link_only_frame(): d = FragmentDecoder(Direction.TX).decode(raw(reset_link_frame)); assert d.summary.startswith("RESET_LINK_STATES"); assert d.tree[0].label.startswith("Link:")
def test_read_request_summary(): d = tx.decode(raw(frames_for(build_integrity_poll(seq=3)))[0]); assert d.summary.startswith("READ seq 3"); assert "g60v1" in d.summary
def test_response_iin_and_objects(): d = rx.decode(...analog response with IIN.DEVICE_RESTART...); assert d.iin & IIN.DEVICE_RESTART; assert "RESPONSE" in d.summary and "g30v1" in d.summary and "DEVICE_RESTART" in d.summary
def test_multi_frame_fragment_decodes_on_last_frame(): first, last = ...; assert rx.decode(first).summary.startswith("segment"); assert "RESPONSE" in rx.decode(last).summary
def test_garbage_app_layer_keeps_link_and_transport(): d = rx.decode(raw(frame_with_user_data(b"\xc0\xff\xff"))); assert d.summary.startswith("app parse error"); assert [n.label.split(":")[0] for n in d.tree] == ["Link", "Transport"]
def test_junk(): assert rx.decode(RawFrame(Direction.RX, b"\x00", 0.0, None, "junk")).summary == "junk, 1 bytes"
```
Frame helpers reuse `dnp3.transport.segmenter`/`DataLinkFrame.build` the way `tests/unit/master/test_tcp_runner.py` builds `analog_response`; import those helpers where they fit.

- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_decode.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `decode.py`.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat: decode each logged frame into a summary and a layer tree`.

---

### Task 4: Frame log

**Files:**
- Create: `src/dnp3/web/framelog.py`
- Test: `tests/unit/web/test_framelog.py`

**Interfaces:**
- Consumes: `RawFrame`, `Direction` (Task 2), `FrameDecode`, `TreeNode` (Task 3).
- Produces:
  - `class EntryKind(StrEnum): FRAME = "frame"; EVENT = "event"`
  - `@dataclass(frozen=True) class LogEntry: number: int; time: float; kind: EntryKind; direction: Direction | None; data: bytes; summary: str; tree: tuple[TreeNode, ...]; error: bool`
  - `class FrameLog: __init__(self, max_entries: int = 50_000); add_frame(self, raw: RawFrame, decode: FrameDecode) -> LogEntry; add_event(self, text: str, time: float, *, error: bool = False) -> LogEntry; entries(self, *, before: int | None = None, limit: int | None = None) -> list[LogEntry]; get(self, number: int) -> LogEntry | None; clear(self) -> None; last_rx_number: int | None (property); subscribe(self, callback: Callable[[LogEntry], None]) -> Callable[[], None]` (returns an unsubscribe function)

Numbers start at 1 and never repeat, also across `clear()`. The buffer drops the oldest entry past `max_entries`. `entries(before=n, limit=k)` returns the k entries with number < n, oldest first. `error` is True for junk/bad frames and for events added with `error=True`.

- [ ] **Step 1: Write the failing tests** `test_numbers_increase_and_survive_clear`, `test_oldest_dropped_past_max` (`max_entries=3`, add 5, numbers are `[3, 4, 5]`), `test_entries_before_and_limit`, `test_subscriber_gets_each_entry_and_can_unsubscribe`, `test_last_rx_number_tracks_rx_frames_only`, `test_junk_frame_marked_error`.
- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_framelog.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** with a `collections.deque(maxlen=max_entries)`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: keep logged frames and link events in a bounded log`.

---

### Task 5: Text and pcap export

**Files:**
- Create: `src/dnp3/web/export.py`
- Test: `tests/unit/web/test_export.py`

**Interfaces:**
- Consumes: `LogEntry`, `EntryKind` (Task 4), `Direction` (Task 2).
- Produces:
  - `@dataclass(frozen=True) class Endpoints: transport: Literal["tcp", "udp"]; master: tuple[str, int]; outstation: tuple[str, int]`
  - `def to_text(entries: Iterable[LogEntry]) -> str`
  - `def to_pcap(entries: Iterable[LogEntry], endpoints: Endpoints) -> bytes`

Text: one block per entry: `#number  HH:MM:SS.mmm  TX|RX|--  len  summary`, then the tree indented two spaces per level, then the hex dump 16 bytes per line with offsets. Events have no hex.

Pcap: classic pcap, little-endian magic `0xa1b2c3d4`, version 2.4, snaplen 65535, network `228` (LINKTYPE_IPV4). Only FRAME entries, each as one packet: IPv4 header (version 4, IHL 5, TTL 64, protocol 6 or 17, valid header checksum, DF set) + TCP header (20 bytes, flags PSH|ACK, window 65535, checksum 0) or UDP header (checksum 0) + `entry.data`. TX packets go master -> outstation, RX the reverse. TCP sequence numbers start at 1 per direction and advance by payload length; the ack field is the other direction's next sequence number. An endpoint host that is not an IPv4 literal is replaced by `192.0.2.1` (master) or `192.0.2.2` (outstation), RFC 5737 test addresses. Timestamps come from `entry.time` (seconds, microseconds).

- [ ] **Step 1: Write the failing tests**

```python
def test_pcap_header(): data = to_pcap([], EP); assert struct.unpack("<IHHiIII", data[:24]) == (0xA1B2C3D4, 2, 4, 0, 0, 65535, 228)
def test_pcap_tcp_roundtrip(): packets = parse_pcap(to_pcap([tx(F1), rx(F2), tx(F3)], EP_TCP))  # small parser in the test
    assert [p.payload for p in packets] == [F1, F2, F3]
    assert (packets[0].src, packets[0].dport) == (("10.0.0.5", 50000), 20000)
    assert packets[2].seq == 1 + len(F1) and packets[1].ack == 1 + len(F1)
    assert all(ipv4_checksum_ok(p) for p in packets)
def test_pcap_udp(): ...protocol 17, UDP length == 8 + len(payload)
def test_pcap_skips_events_and_maps_hostnames(): EP with host "outstation" -> dst "192.0.2.2"; event entries absent
def test_text_contains_summary_tree_and_hex(): text = to_text([entry]); assert "RESPONSE seq 3" in text and "  Link:" in text and "0000  05 64" in text
```
- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_export.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** with `struct` and `ipaddress`.
- [ ] **Step 4: Run.** Expected: PASS. Manually open one generated pcap in Wireshark if available and confirm the DNP3 dissector decodes it; note the result in the task report.
- [ ] **Step 5: Commit** `feat: download the frame log as text or as a Wireshark capture`.

---

### Task 6: Settings

**Files:**
- Create: `src/dnp3/web/settings.py`
- Test: `tests/unit/web/test_settings.py`

**Interfaces:**
- Produces:
  - `class Transport(StrEnum): TCP = "tcp"; UDP = "udp"`
  - `class ScanKind(StrEnum): INTEGRITY = "integrity"; CLASS1 = "class1"; CLASS2 = "class2"; CLASS3 = "class3"; CLASS123 = "class123"; RANGE = "range"`
  - `@dataclass(frozen=True) class ScanSettings: id: str; kind: ScanKind; interval: float; enabled: bool = True; group: int = 0; variation: int = 0; start: int = 0; stop: int = 0`
  - `@dataclass(frozen=True) class ConnectionSettings: transport: Transport = Transport.TCP; host: str = "127.0.0.1"; port: int = 20000; master_address: int = 1; outstation_address: int = 10; response_timeout: float = 5.0; udp_local_port: int = 0; disable_unsolicited_on_startup: bool = True; time_sync_on_startup: bool = False; startup_integrity_poll: bool = True; enable_unsolicited_on_startup: bool = True`
  - `@dataclass(frozen=True) class Settings: connection: ConnectionSettings = ConnectionSettings(); scans: tuple[ScanSettings, ...] = DEFAULT_SCANS`
  - `DEFAULT_SCANS = (ScanSettings("integrity", ScanKind.INTEGRITY, 3600.0), ScanSettings("events", ScanKind.CLASS123, 5.0))`
  - `class SettingsError(ValueError)` (message names the field)
  - `def connection_from_dict(data: Mapping[str, object]) -> ConnectionSettings`
  - `def scan_from_dict(data: Mapping[str, object]) -> ScanSettings`
  - `def settings_to_dict(settings: Settings) -> dict[str, object]`
  - `def load_settings(path: Path) -> tuple[Settings, str | None]` (second item is a warning)
  - `def save_settings(path: Path, settings: Settings) -> None`

Validation (raise `SettingsError`): host non-empty, at most 253 chars, no whitespace; port 1-65535; `udp_local_port` 0-65535; link addresses 0-65519 (65520-65535 are reserved, IEEE 1815-2012 9.2.5.3), master != outstation; `response_timeout` 0.1-60; scan `interval` 1-86400 s; scan id 1-32 chars `[A-Za-z0-9_-]`, unique within a list; RANGE scans: group 1-255, variation 0-255, `0 <= start <= stop <= 65535`. Wrong JSON types (string for port, bool for int) are errors; missing keys take defaults. `load_settings`: missing file -> defaults, no warning; unreadable JSON or invalid values -> defaults and a warning naming the file and the problem. `save_settings` writes a temp file in the same directory and `os.replace`s it, creating the directory if needed.

- [ ] **Step 1: Write the failing tests** `test_defaults_roundtrip`, `test_missing_keys_take_defaults`, parametrized `test_invalid_connection` over (`port=0`, `port=70000`, `port="20000"`, `outstation_address=65520`, `master_address=outstation_address`, `host=""`, `response_timeout=0`), parametrized `test_invalid_scan` over (`interval=0`, `RANGE stop<start`, `group=0`, bad id, duplicate ids via a helper `scans_from_list`), `test_missing_file_gives_defaults_without_warning`, `test_corrupt_file_gives_defaults_with_warning` (write `"{not json"`), `test_out_of_range_file_gives_defaults_with_warning`, `test_save_then_load`, `test_save_creates_directory`.
  Add `def scans_from_list(items: Sequence[Mapping[str, object]]) -> tuple[ScanSettings, ...]` to the interface for the uniqueness check.
- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_settings.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: validate and persist web master settings`.

---

### Task 7: Point store

**Files:**
- Create: `src/dnp3/web/points.py`
- Test: `tests/unit/web/test_points.py`

**Interfaces:**
- Produces:
  - `class PointType(StrEnum): BINARY_INPUT = "binary_input"; DOUBLE_BIT = "double_bit"; BINARY_OUTPUT = "binary_output"; ANALOG_INPUT = "analog_input"; ANALOG_OUTPUT = "analog_output"; COUNTER = "counter"; FROZEN_COUNTER = "frozen_counter"; OCTET_STRING = "octet_string"`
  - `@dataclass(frozen=True) class PointRow: type: PointType; index: int; value: bool | int | float | str; flags: tuple[str, ...]; timestamp: float | None; timestamp_quality: str; source: str; group: int; variation: int; frame: int | None; changed: bool` (`source` is `"static"`, `"event"` or `"unsolicited"`; `value` is the double-bit state name or the octet string as hex)
  - `class PointStore(DefaultSOEHandler): __init__(self, on_update: Callable[[list[PointRow]], None], last_rx_frame: Callable[[], int | None]); rows(self) -> list[PointRow]; clear(self) -> None`

Each `on_*` override calls `super()` then builds one `PointRow` per value and calls `on_update` once per callback with the batch. Flags are the set names of `BinaryQuality`, `AnalogQuality`, `CounterQuality` or `DoubleBitQuality` (empty tuple when `header.flags_valid` is False). `source` is `"unsolicited"` if `info.is_unsolicited`, else `"event"` if `header.is_event`, else `"static"`. `frame` is `last_rx_frame()` at callback time. `changed` is True when the previous row for the same type and index had a different value or flags (False for a first sighting). `rows()` is sorted by type then index.

- [ ] **Step 1: Write the failing tests** `test_analog_row_fields` (value, flags `("ONLINE",)`, group 30, source static, frame from the callable), `test_unsolicited_source`, `test_event_source`, `test_changed_only_on_value_or_flag_change`, `test_double_bit_and_octet_string_values`, `test_no_flags_when_variation_has_none`, `test_clear`.
- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_points.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: turn master values into point table rows`.

---

### Task 8: Scan scheduler

**Files:**
- Create: `src/dnp3/web/scans.py`
- Test: `tests/unit/web/test_scans.py`

**Interfaces:**
- Consumes: `ScanSettings`, `ScanKind` (Task 6).
- Produces:
  - `@dataclass(frozen=True) class ScanState: settings: ScanSettings; next_due: float | None; last_run: float | None; last_result: str | None; running: bool` (`next_due` None when disabled; `last_result` is `"ok"` or the error text)
  - `class ScanScheduler: __init__(self, run: Callable[[ScanSettings], Awaitable[None]], on_change: Callable[[list[ScanState]], None], clock: Callable[[], float] = time.monotonic, wall_clock: Callable[[], float] = time.time); set_scans(self, scans: Sequence[ScanSettings]) -> None; start(self) -> None; states(self) -> list[ScanState]; async tick(self) -> None; async run_now(self, scan_id: str) -> None; async run_forever(self, stop: asyncio.Event) -> None`

Rules: `start()` (called on each connect) sets every enabled scan due at `now + interval`, so missed scans from an outage are skipped and the startup sequence covers the connect-time integrity poll. `tick()` runs each due scan once, in table order, one at a time; after a run `next_due = finish + interval`. An exception from `run` is caught, stored as `last_result`, and does not stop later scans; `asyncio.CancelledError` propagates. `set_scans` keeps state for ids whose settings are unchanged; a new or edited scan is due at `now + interval`; removed ids disappear. `run_now` runs a scan regardless of its due time and reschedules it. `run_forever` loops `tick()` and sleeps until the earliest due time, at most 0.5 s, until `stop` is set. `on_change` is called after every state change. `last_run` uses `wall_clock` (shown in the browser); due times use `clock`.

- [ ] **Step 1: Write the failing tests** using a fake clock list: `test_nothing_due_right_after_start`, `test_due_after_interval_then_rescheduled`, `test_failure_recorded_and_next_scan_still_runs`, `test_disabled_scan_never_runs`, `test_set_scans_keeps_unchanged_and_resets_edited`, `test_run_now_runs_and_reschedules`, `test_restart_skips_missed_scans` (advance clock by 10 intervals, call `start()`, one `tick()` runs nothing), `test_on_change_called`.
- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_scans.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: run configurable scans on a schedule`.

---

### Task 9: Session

**Files:**
- Create: `src/dnp3/web/session.py`
- Test: `tests/unit/web/test_session.py`

**Interfaces:**
- Consumes: Tasks 2-8; `MasterRunner`, `Master`, `MasterConfig`, `CommandBuilder`, `AnalogOutputVariation`, `ControlCode`, `LinkError`, `MasterRunnerError`, `RequestRejectedError`, `TimeSyncError`, `ResponseTimeoutError`; `TcpClientChannel`/`TcpConfig`; `UdpChannel`/`UdpConfig`.
- Produces:
  - `class LinkState(StrEnum): OFFLINE = "offline"; CONNECTING = "connecting"; ONLINE = "online"`
  - `@dataclass(frozen=True) class SessionStatus: state: LinkState; error: str | None; iin: tuple[str, ...]; endpoints: Endpoints | None`
  - `@dataclass(frozen=True) class ControlRequest: kind: Literal["crob", "analog"]; index: int; mode: Literal["direct", "sbo"]; code: Literal["latch_on", "latch_off", "pulse_on", "pulse_off", "trip", "close"] = "latch_on"; on_time: int = 1000; off_time: int = 1000; count: int = 1; value: float = 0.0; variation: AnalogOutputVariation = AnalogOutputVariation.INT32`
  - `@dataclass(frozen=True) class CommandResultRow: time: float; request: ControlRequest; points: tuple[tuple[int, str, str], ...]; error: str | None` (each point is index, `CommandPointState` name, `CommandStatus` name)
  - `class SessionError(Exception)` (action refused: not connected, or already connecting)
  - `ChannelFactory = Callable[[ConnectionSettings], Channel]`; `def default_channel(settings: ConnectionSettings) -> Channel`
  - `class Session: __init__(self, *, log: FrameLog, on_status: Callable[[SessionStatus], None], on_points: Callable[[list[PointRow]], None], on_scans: Callable[[list[ScanState]], None], on_command: Callable[[CommandResultRow], None], channel_factory: ChannelFactory = default_channel); status: SessionStatus (property); points: PointStore (property); scheduler: ScanScheduler (property); async connect(self, connection: ConnectionSettings, scans: Sequence[ScanSettings]) -> None; async disconnect(self) -> None; async integrity_poll(self) -> None; async class_poll(self, class_1: bool, class_2: bool, class_3: bool) -> None; async range_read(self, group: int, variation: int, start: int, stop: int) -> None; async operate(self, request: ControlRequest) -> CommandResultRow; async enable_unsolicited(self) -> None; async disable_unsolicited(self) -> None; async time_sync(self) -> None; async clear_restart(self) -> None; set_scans(self, scans: Sequence[ScanSettings]) -> None; async run_scan_now(self, scan_id: str) -> None`

Lifecycle:
- `connect`: refuse unless OFFLINE. CONNECTING; build channel via factory, wrap in `TapChannel` whose sink decodes (one `FragmentDecoder` per direction, reset on connect) and appends to the log; update IIN from each `FrameDecode.iin`. Build `MasterRunner(master=Master(handler=PointStore(...), config=MasterConfig(address=..., outstation_address=..., response_timeout=..., startup flags..., react_to_restart=False, integrity_on_event_overflow=False, time_sync_on_need_time=False)), channel=tap)`. `await runner.open()`; failure -> OFFLINE with error, log event (error), re-raise nothing. Then `startup()`: `RequestRejectedError`, `TimeSyncError`, `ResponseTimeoutError` -> log event (error) and continue online; `LinkError`/`ChannelError` -> drop. Then ONLINE, log `"connected to host:port"`, fill `endpoints` from the channel's addresses, `scheduler.set_scans(scans)`, `scheduler.start()`, start two tasks: `scheduler.run_forever(stop)` and an unsolicited loop calling `runner.listen_unsolicited(timeout=1.0)` (it gives way to queued requests; the runner confirms unsolicited fragments).
- Manual actions go straight to the runner, which serializes them with its own lock (one outstanding request per association, IEEE 1815-2012 4.3). Each is wrapped by one helper: refuse with `SessionError("not connected")` unless ONLINE; `ResponseTimeoutError`, `RequestRejectedError`, `TimeSyncError` -> log event (error), re-raise; `LinkError`, `ChannelError`, `MasterRunnerError` while the link is gone -> drop, re-raise.
- Drop (`_drop(error)`): once only; set OFFLINE with the error text, log event (error) `"link lost: <error>"`, set the stop event, cancel both tasks, `runner.close()`, close the tap. Requests waiting on the runner lock then fail with `MasterRunnerError` and are never sent; nothing is queued for the next connect.
- `disconnect`: same teardown, log `"disconnected"`, no error.
- `operate`: build with `CommandBuilder` (`trip` -> `ControlCode.TRIP_PULSE_ON`, `close` -> `ControlCode.CLOSE_PULSE_ON`, pulses use on/off/count), `direct_operate` or `select_and_operate`; emit and return a `CommandResultRow`; on failure emit a row with `error` set, then re-raise.
- No automatic IIN reactions: the IIN badges show the bits and the user presses the buttons. State this in the module docstring with the reason (a test bench sends only what the user scheduled or clicked).
- Scan runner callback maps `ScanKind` to `integrity_poll`, `class_poll`, or `request(master.build_range_poll(...))`.

- [ ] **Step 1: Write the failing tests.** Use `create_channel_pair()` and the `FakeOutstation` helpers from `tests/unit/master/test_tcp_runner.py` with a `channel_factory` returning the master end. Startup flags off unless a test needs them.

```python
async def test_connect_goes_online_and_logs(): assert session.status.state is LinkState.ONLINE; assert any("connected" in e.summary for e in log.entries())
async def test_open_failure_stays_offline_with_error(): factory raises ChannelError; assert status.state is OFFLINE and status.error
async def test_rejected_startup_step_stays_online(): outstation answers ENABLE_UNSOLICITED with IIN NO_FUNC_CODE_SUPPORT; assert ONLINE; assert an error event in the log
async def test_integrity_poll_fills_points_and_iin(): fake answers with g30 and IIN DEVICE_RESTART; assert rows and "DEVICE_RESTART" in status.iin
async def test_frames_logged_in_both_directions(): assert {e.direction for e in log.entries() if e.kind is EntryKind.FRAME} == {TX, RX}
async def test_direct_operate_result_row(): fake echoes CROB with SUCCESS; row.points == ((3, "SUCCESS", "SUCCESS"),)
async def test_select_before_operate(): two requests SELECT then OPERATE seen by the fake
async def test_link_drop_goes_offline_and_waiting_control_fails():
    # start a poll the fake never answers, queue an operate behind it, then close the fake's channel
    # assert status OFFLINE with error; operate raised; reconnect and assert the fake never receives OPERATE/DIRECT_OPERATE
async def test_unsolicited_while_idle_updates_points_and_is_confirmed()
async def test_actions_refused_when_offline(): with pytest.raises(SessionError): await session.integrity_poll()
async def test_disconnect_then_connect_again()
async def test_scan_runs_while_connected_and_stops_on_disconnect(): short interval with a fake clock is not needed; interval 1 s and assert the fake saw a class poll within 3 s
```
- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_session.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `session.py`.
- [ ] **Step 4: Run** the tests, then the whole unit suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: drive one outstation session for the web master`.

---

### Task 10: Web server, websocket protocol and CLI

**Files:**
- Create: `src/dnp3/web/server.py`, `src/dnp3/web/__main__.py`, placeholder `src/dnp3/web/static/index.html` (replaced in Task 11)
- Test: `tests/unit/web/test_server.py`, `tests/unit/web/test_main.py`

**Interfaces:**
- Consumes: Tasks 4-9.
- Produces:
  - `def create_app(*, data_dir: Path, max_frames: int = 50_000, channel_factory: ChannelFactory = default_channel) -> web.Application`
  - `def main(argv: Sequence[str] | None = None) -> None` in `__main__.py`; options `--host` (default `0.0.0.0`), `--port` (8080), `--data-dir` (default env `DNP3_WEB_DATA` or `./dnp3-web-data`), `--max-frames` (50000).

Routes: `GET /` -> `static/index.html`; `GET /static/{name}` -> static files (`importlib.resources`); `GET /ws` -> websocket; `GET /download/log.txt` and `GET /download/log.pcap` (`Content-Disposition: attachment; filename=dnp3-log-<YYYYmmdd-HHMMSS>.txt|.pcap`; pcap uses the session's endpoints, or `Endpoints(settings transport, ("192.0.2.1", 0), (host, port))` when never connected).

Websocket protocol, JSON objects with a `type` field.

Browser -> server:

| type | fields |
|---|---|
| `connect` | `connection` (ConnectionSettings dict) |
| `disconnect` | |
| `read` | `kind`: `integrity` / `class` (`class_1`, `class_2`, `class_3` bools) / `range` (`group`, `variation`, `start`, `stop`) |
| `action` | `name`: `enable_unsolicited` / `disable_unsolicited` / `time_sync` / `clear_restart` |
| `command` | ControlRequest fields |
| `scans` | `scans`: list of scan dicts |
| `scan_now` | `id` |
| `log_page` | `before`, `limit` (1-1000) |
| `frame` | `number` |
| `log_clear` | |

Server -> browser: `snapshot` (on open: `status`, `settings`, `scans`, `points`, `log` = last 500 entries), `status`, `scans`, `points` (`rows`), `log` (`entries`: number, time, kind, direction, length, summary, error), `log_page` (`entries`, `before`), `frame` (`number`, `tree` as nested `{label, children}`, `hex`), `command_result`, `settings`, `warning` (`message`, for example a settings-file warning on start), `error` (`message`, `request_type`).

Rules: every incoming message is validated (settings validation from Task 6 for connection and scans; ints in range for reads; `ControlRequest` fields in range: index 0-65535, count 0-255, on/off time 0-4294967295 ms) before anything is sent. Invalid input, `SessionError`, and request failures reply `error` to the sender only and keep the socket open. Long actions run as tasks so the socket keeps reading. `connect` and `scans` save settings to `data_dir/settings.json`. State pushes go to every open socket; `points` and `log` pushes are batched and flushed every 100 ms. The server never connects on its own at start; only a `connect` message does. Each `scans` push carries, per scan, its settings plus `last_run` (epoch seconds), `last_result`, `running` and `due_in` (seconds until next run, or null), so the browser can show a countdown without the server's clock. A settings warning from `load_settings` is logged as an event and sent as `warning` in each new snapshot until the next save.

- [ ] **Step 1: Write the failing tests** with `aiohttp.test_utils.TestServer`/`TestClient` under pytest-asyncio and a `channel_factory` wired to a `FakeOutstation` pair:
  `test_index_served`, `test_static_js_served`, `test_snapshot_on_open`, parametrized `test_bad_message_gets_error_and_socket_stays_open` over (`"not json"`, `{"type": "nope"}`, `connect` with port 70000, `connect` with outstation_address 65520, `scans` with interval 0, `command` with index -1, `read` range with stop < start), `test_connect_saves_settings`, `test_two_sockets_both_get_status`, `test_integrity_read_pushes_points_and_log`, `test_frame_detail`, `test_download_text_and_pcap` (pcap starts with the magic), `test_corrupt_settings_file_starts_with_warning`, and in `test_main.py` `test_parse_args_defaults` and `test_env_data_dir`.
- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_server.py tests/unit/web/test_main.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `server.py` and `__main__.py` (`web.run_app(create_app(...), host=..., port=...)`).
- [ ] **Step 4: Run.** Expected: PASS. Then `uv run python -m dnp3.web --port 8080` starts and `GET /` returns 200.
- [ ] **Step 5: Commit** `feat: serve the web master over HTTP and a websocket`.

---

### Task 11: Browser UI

**Files:**
- Create/replace: `src/dnp3/web/static/index.html`, `src/dnp3/web/static/app.js`, `src/dnp3/web/static/style.css`
- Test: extend `tests/unit/web/test_server.py` with `test_ui_files_reference_each_other` (index links `app.js` and `style.css`, both served with the right content types) and `test_wheel_includes_static` (`uv build`, then the wheel lists `dnp3/web/static/app.js`; mark it slow if needed).

Layout (the split layout from the mockup in the spec):
- Top bar row 1: transport select, host, port, master address, outstation address, response timeout, UDP local port (shown for UDP only), startup checkboxes (collapsed under a "Startup" toggle), Connect/Disconnect, status pill (offline/connecting/online), last error text, IIN badges (error bits IIN2 styled as errors).
- Row 2: Integrity, Class 1, Class 2, Class 3 buttons; range read (group, variation, start, stop, Read); Enable unsolicited, Disable unsolicited, Time sync, Clear restart.
- Row 3 (collapsible): scan table with kind, interval, enabled, last run, last result, countdown, Run now, delete; Add scan; edits send `scans`.
- Top half, left: point tabs with row counts; table columns index, value, flags, time (+ quality), source; a changed row flashes about 1 s; clicking a row selects its frame in the log; clicking an output row fills the control form.
- Top half, right: control form (binary: index, operation, on/off time, count; analog: index, value, variation; mode; Send) and the last 10 results.
- Bottom half: frame list (number, time, TX/RX, length, summary; error rows highlighted), filter by direction, text filter, Pause/Resume, Clear, Download text, Download pcap; on select, the decode tree (collapsible) and the hex dump. Older rows load with `log_page` when scrolled to the top. Keep at most 5,000 rows in the DOM.
- Errors from the server show as a dismissible banner. The socket reconnects to the server (not the outstation) every 2 s if the page loses it, and re-renders from the next snapshot.
- Monospace for data, dense, readable at 1366x768; light and dark via `prefers-color-scheme`. Plain ES2020 modules, no libraries, no build step.

- [ ] **Step 1: Write the failing tests** above.
- [ ] **Step 2: Run** `uv run pytest tests/unit/web/test_server.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the three files.
- [ ] **Step 4: Run** the tests. Expected: PASS. Then start the server against `python -m dnp3.mesa --port 20000` (in WSL) and click through: connect, integrity, a scan, a latch on a binary output, a frame selection, both downloads. Report what was checked.
- [ ] **Step 5: Commit** `feat: browser UI for the web master`.

---

### Task 12: End-to-end test, Docker image and guide

**Files:**
- Create: `tests/integration/test_web_master_e2e.py`
- Create: `docker/web/Dockerfile`, `docker/web/compose.yaml`, `.dockerignore`
- Create: `docs/web-master.md`; Modify: `README.md` (one short section linking the guide); Modify: `CHANGELOG.md` if it has an Unreleased section.

**Interfaces:**
- Consumes: `create_app` (Task 10); `Outstation`, `OutstationTcpRunner` as used in `tests/integration/test_tcp_master_runner_e2e.py`.

- [ ] **Step 1: Write the failing test** `test_web_master_against_live_outstation` (TCP, port 0 on 127.0.0.1): through the websocket, connect, integrity read, assert analog rows arrive; operate a binary output, assert `command_result` SUCCESS; stop the outstation, assert `status` offline with an error; download pcap, assert it parses. Also `test_web_master_over_udp` if dnp3py has a UDP-capable outstation path; otherwise test UDP against a `FakeOutstation` on a real `UdpChannel` pair.
- [ ] **Step 2: Run in WSL** `uv run pytest tests/integration/test_web_master_e2e.py -v`. Expected: FAIL only if something above is wrong; fix the cause in the owning module.
- [ ] **Step 3: Docker.** `Dockerfile`: `python:3.14-slim`, copy the repo, `pip install --no-cache-dir '.[web]'` (hatch-vcs needs a version: pass `SETUPTOOLS_SCM_PRETEND_VERSION` build arg defaulting to `0.0.0+docker`), non-root user `dnp3`, `ENV DNP3_WEB_DATA=/data`, `VOLUME /data`, `EXPOSE 8080`, `CMD ["python", "-m", "dnp3.web"]`. `compose.yaml`: service `web` (build `../..` with that Dockerfile, ports `8080:8080`, volume `dnp3-web-data:/data`) and service `outstation` (same image, `command: python -m dnp3.mesa --host 0.0.0.0 --port 20000`), one network. Guide states: connect to host `outstation`, port 20000 inside compose; for a device on the LAN use its IP; for UDP unsolicited to a fixed port publish that UDP port or use `network_mode: host` (Linux); no authentication, anyone who reaches port 8080 can operate the outstation.
- [ ] **Step 4: Verify** in WSL: `docker compose -f docker/web/compose.yaml up --build -d`, `curl -s localhost:8080/ | head -5` returns the page, connect to `outstation` from the browser and run an integrity poll, then `docker compose ... down`. If Docker is not available in WSL, say so in the report instead of claiming it ran.
- [ ] **Step 5: Full gate** (WSL): `uv run ruff check src tests`, `uv run ruff format --check src tests`, `uv run mypy src/`, `uv run pytest tests/ --cov=src/dnp3 --cov-fail-under=95`. Expected: all pass.
- [ ] **Step 6: Commit** `feat: Docker image and guide for the web master` (test in the same commit).
