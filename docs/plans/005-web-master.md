# Web master: a browser GUI for exploratory testing of an outstation

Status: design, awaiting approval. Date: 2026-12-16.

## Intent

Karl develops a DNP3 outstation and tests it with dnp3py's master. Today that
means hand-written scripts. This project gives the master a browser GUI that
runs in a Docker container, so poking at the outstation under development is
faster than editing a script: connect, scan, read, operate, and watch every
frame on the wire.

The model is DNPScop Master
(https://github.com/CommunicationTools/DNPScopMaster), a desktop DNP3 master
test tool, cut down to one outstation and to normal master requests. It is a
developer's test bench, not an operator HMI or a production master.

Success: Karl stops writing throwaway scripts to check how the outstation
behaves, and uses this page instead. When the outstation misbehaves, the frame
log shows exactly what went over the wire, and Karl can download it.

## Goals

1. Talk to **one outstation** at a time, over **TCP or UDP**. Disconnect and
   connect to a different one without restarting the container.
2. Show the outstation's **points** as they arrive, by type, with no point list
   to configure first.
3. Send **controls**: CROB on binary outputs and analog output values, by direct
   operate or select-before-operate, with the per-point result shown.
4. Run **configurable scans** (periodic polls) and **manual reads**.
5. A **live frame log** like Wireshark: frame list, decoded layers of the
   selected frame, raw bytes. Downloadable as text and as a capture file that
   Wireshark opens.
6. Ship as a **Docker image**, plus a compose file that runs it next to a
   simulated outstation.

## Non-goals (first version)

- Several outstations or several channels at once.
- Serial links, TLS.
- Secure Authentication, file transfer (they live on the `wits` branch; not
  part of this work).
- Hand-built, malformed or fuzzing requests. Only the requests the master
  already sends.
- User accounts or passwords. The page runs on a trusted local network.
- HMI displays, trend charts, point maps with engineering scaling, workspaces
  with several saved setups.

## Anti-goals

- Changing the core library's behavior to suit the GUI. The GUI is a client of
  the public master API. If the GUI needs something the master lacks, that is a
  separate, reviewed library change, not a side effect of this work.
- Adding runtime dependencies to the core package. `pip install dnp3py` must
  stay dependency-free.
- A frontend toolchain (Node, npm, bundlers). The browser code is static files
  served by the Python server.
- A log that lies: the frame log must show the bytes that actually crossed the
  socket, not a re-encoding of what the master meant to send.
- Touching `src/dnp3/outstation/` (upstream's code; Karl uses the master only).

## Constraints

- Python 3.11 to 3.14, mypy strict, ruff, 120-column lines, double quotes.
- TDD, coverage threshold 95% over `src/dnp3`, which includes the new package.
- Must run in WSL Debian like CI; some TCP tests hang on Windows.
- Repo conventions in `CLAUDE.md` apply: conventional commits, comments state
  the why and cite IEEE 1815-2012 sections, no mention of this plan in code,
  comments, tests or commit messages.
- dnp3py is a fork that syncs from upstream; new code should sit in new files
  so syncs don't conflict.

## Decided with Karl

- One outstation at a time; TCP and UDP.
- No password. Local network only. Sometimes the outstation runs in another
  Docker container.
- First scope is reads and controls with normal requests.
- **Split layout** (chosen from mockups): points and controls on top, frame log
  always visible below.
- Scans are configurable from the page.
- The log can be downloaded as text and as a Wireshark capture.
- No automatic reconnect: a dropped link shows the error and waits for Connect.

## The screen

One page, split vertically.

### Top bar

Row 1, the connection:

- Transport: TCP or UDP.
- Outstation host and port (default 20000). A container name works when both
  containers share a Docker network.
- Master link address and outstation link address.
- Response timeout.
- UDP only: local port to bind, for outstations that send unsolicited
  responses to a fixed master port (see `UdpConfig.local_port`).
- Connect / Disconnect button.
- Status: offline, connecting, online, with the last error if the link failed.
- **IIN badges**: every set internal indication bit from the latest response,
  as a named badge (DEVICE_RESTART, NEED_TIME, CLASS_1_EVENTS, ...). Error bits
  (e.g. NO_FUNC_CODE_SUPPORT, OBJECT_UNKNOWN, PARAMETER_ERROR) stand out.
  (Karl's interest, inferred from their clicks on the mockup that showed them.)

Row 2, manual actions:

- Integrity poll; class 1, class 2, class 3 poll.
- Range read: a group/variation picker and start/stop index.
- My call: Enable unsolicited, Disable unsolicited, Time sync, Clear restart.
  These are normal master requests and the first things checked on a new
  outstation.

Row 3, the scan table (collapsible). See "Scans" below.

### Top half, left: points

Tabs per point type: binary input, double-bit binary input, binary output
status, analog input, analog output status, counter, frozen counter, octet
string. Each table has columns index, value, quality flags (decoded names),
timestamp (with its timestamp quality), and source (static, event, unsolicited).
Rows appear as the outstation reports them, sorted by index. A row flashes
briefly when its value or flags change. A tab shows its row count.

My call: clicking a point row selects, in the frame log, the frame that last
carried that point.

### Top half, right: controls

- Binary output: index; operation latch on, latch off, pulse on, pulse off,
  trip, close; for pulses the on time, off time and count.
- Analog output: index; value; variation 16-bit, 32-bit, float, double.
- Mode: direct operate or select-before-operate.
- Send button. The result appears below as one line per point: index, status
  code name (SUCCESS, TIMEOUT, NOT_SUPPORTED, ...), and a timestamp. Keep the
  last few results.
- My call: selecting a binary or analog output row in the points tables fills
  in the control form's index.

#### Writing an octet string

Intent: set a g110 octet string on the outstation under test, such as a station
name ("MyStation"), and see what it stored. Text only for now; raw bytes (hex
entry) are a non-goal until asked for.

Approaches considered: (A) a third type in the control form, (B) editing the
value in the point table, (C) a separate write panel. Karl picked A: it reuses
the form and the result list; B only works for points already reported and has
no place for a rejected write; C is extra screen space for one object kind.

- Octet string is a third type next to binary output and analog output, with
  index and a text field. The mode choice is hidden for it: g110 is set with a
  plain WRITE (function code 2), not select or operate.
- Text must be printable ASCII, 1 to 255 characters (the g110 variation is the
  length, 1..255). The page rejects anything else before sending, and the
  server checks again.
- The result goes in the same list as controls: success, or the error (rejected
  with the IIN bits the outstation set, timeout, link failure).
- My call: after a successful write the master reads that one point back
  (g110v0, start-stop range on the index), since a WRITE response carries no
  value. The point table then shows what the outstation stored.
- My call: selecting an octet string row in the points tables fills in the
  index and selects the octet string type.

### Bottom half: frame log

- Frame list: number, time (ms), direction (TX/RX), length, summary line
  (link function, and for frames carrying a complete application fragment: the
  function code, sequence, IIN and object headers, like
  `RESPONSE seq 3 IIN 0x8000 g1v2 [0-7] g30v1 [0-9]`).
- Decoded pane for the selected frame: a collapsible tree of link header,
  transport header, and application header plus object headers when the
  frame completes a fragment. For a fragment spread over several frames,
  the decode of the fragment is shown on the frame that completed it.
- Raw bytes pane: hex dump with offsets; selecting a tree node highlights its
  bytes if practical (builder's call whether to do this in the first version).
- Controls: pause / resume live scrolling (new frames still recorded), filter by
  direction, text filter on the summary, clear.
- Download: text (the list with decodes and hex) and pcap (see below).
- Non-frame events go in the same list as distinct rows: connected,
  disconnected, response timeout, link error, scan failure. Without them a gap
  in the log is a puzzle.

## Scans

A table, one row per scan: type, interval, enabled switch, last run time, last
result (ok / error text), countdown to the next run, and a "run now" button.
Rows can be added, edited, removed and toggled while connected; changes apply
immediately.

Types: integrity (class 0123), class 1, class 2, class 3, class 1+2+3, and a
range read of one group/variation over an index range.

Defaults for a new connection (my call; a common master default): integrity at
connect and every hour, class 1+2+3 every 5 seconds. A connect also runs the
master's startup sequence (`MasterRunner.startup()`); its flags (disable
unsolicited at startup, time sync, startup integrity, enable unsolicited) are
checkboxes in the connection settings.

Manual reads, controls and scans share the one runner. A request waits for the
one on the wire, then goes; nothing is dropped. The master handles one request
at a time (IEEE 1815-2012 allows one outstanding solicited request per
association), so the GUI needs a single queue in front of the runner.

The builder decides whether to drive scans with the existing
`PollScheduler`/`run_polls()` or with a scheduler in the web package. Note that
`run_polls()` also acts on IIN bits (NEED_TIME, DEVICE_RESTART, class event
bits). If the GUI scheduler replaces it, decide and document whether those IIN
reactions still happen; Karl should be able to see them in the log either way.

Decided with Karl: **no automatic reconnect.** When the link drops (peer
closes or resets, link error), the page goes offline, shows the error in the
status and the frame log, and waits for the user to press Connect. So the web
package owns a manual open / startup / close lifecycle; it does not use
`MasterRunner.run()`, which redials forever.

My calls on failures while connected:

- A queued control never outlives the link it was queued on. If the link
  drops, queued operates and manual reads fail at once with a visible error,
  and are never replayed after a reconnect. An operate sent minutes after the
  click is worse than one that fails.
- Due scans that fall in a link outage are skipped, not queued up and fired
  together on reconnect.
- A rejected startup step (for example ENABLE_UNSOLICITED refused) is logged
  and shown, and the connection stays online. On a test bench the refusal is
  the finding, not a reason to drop the link.
- A response timeout is logged and shown; on its own it does not drop the
  link.

## Saving settings

Connection settings and the scan table are saved to a JSON file in a Docker
volume (`/data/settings.json` by default) and loaded at startup. Point values
and the log are not saved; only downloads keep them. The page never connects
on its own at container start; the user presses Connect.

## Wireshark capture

The download is a pcap file Wireshark's DNP3 dissector decodes without manual
"Decode As". That means synthetic IPv4 + TCP or UDP headers around each
captured payload, using the real endpoint addresses and ports where known (a
container name resolved at connect time) and the outstation port (20000 by
default) so Wireshark picks the DNP3 dissector. For TCP, synthetic sequence and
acknowledgement numbers must advance consistently per direction so Wireshark
reassembles the stream. Timestamps are capture times. The text download is
for reading without Wireshark.

## How it is built (my calls unless noted)

- **Package**: `src/dnp3/web/`, inside the dnp3py package, run as
  `python -m dnp3.web` (`--host`, `--port` for the web server, default
  `0.0.0.0:8080`; `--data-dir`). New code only; no edits to master, transport
  or outstation modules.
- **Optional extra**: `dnp3py[web]` pulls the web server dependency. The core
  stays dependency-free. Importing `dnp3.web` without the extra fails with a
  clear message naming the extra.
- **Web server**: `aiohttp`, one dependency that serves static files, JSON and
  websockets on the same asyncio loop the master runs on.
- **Browser code**: plain HTML, CSS and JavaScript files under
  `src/dnp3/web/static/`, shipped in the wheel. No build step.
- **Live updates**: one websocket per browser tab. The server pushes point
  updates, frame log rows, IIN, connection state, scan state and command
  results. The browser sends actions (connect, read, operate, scan edits) as
  JSON messages; the server validates every field (port range, link address
  0-65519, index range, interval minimum) before acting. Several tabs see the
  same state; the server owns it.
- **Frame capture**: a channel wrapper around the real TCP or UDP channel,
  injected into `MasterRunner`. It records every write (TX) and read (RX) with a
  timestamp. TCP reads arrive as a byte stream, so the wrapper splits it into
  link frames (start bytes 0x05 0x64, length byte, CRC blocks; IEEE 1815-2012
  9.2) to give one log row per frame, and still records bytes that don't parse
  as a frame (as a "junk" row) rather than dropping them. It does not change
  what the master sees.
- **Decoding**: reuse `dnp3.master.trace` helpers and the application parser
  for summaries and tree nodes. If a needed helper is private, add a thin
  wrapper in the web package; don't change library modules.
- **Points**: a `DefaultSOEHandler` subclass that also emits each update (with
  the header info and the response it came in) to the web state.
- **Log size**: in-memory ring buffer, 50,000 frames by default
  (`--max-frames`). The browser holds the most recent part and fetches older
  rows on scroll; downloads include the whole buffer.
- **Docker**: `docker/web/Dockerfile` (python slim base, non-root user,
  installs the package with the `web` extra, exposes 8080, volume `/data`).
  `docker/web/compose.yaml` runs the web master plus a simulated outstation
  (`python -m dnp3.mesa`, TCP) on one network, so the page can connect to host
  `outstation`. The README section explains: open http://localhost:8080; for a
  real outstation on the LAN use the host's network or port mappings; UDP
  unsolicited to a fixed port needs that UDP port published or host
  networking.
- **Security note** in the README: no authentication; anyone who reaches the
  port can operate the outstation; bind it to a trusted network only.

## Testing

- Unit tests for the frame splitter (including split and coalesced TCP reads,
  junk bytes, bad CRC), the pcap writer (parse the output back; check TCP
  sequence numbers), settings load/save and validation, the scan scheduler
  (fake clock), the request queue, and every websocket message type.
- Integration tests using `aiohttp`'s test client against a master talking to
  dnp3py's outstation over the in-process simulator channel: connect, scan,
  read, direct operate, select-before-operate, disconnect, reconnect.
- A Hypothesis property test for the frame splitter: any chunking of a valid
  frame stream yields the same frames.
- No JavaScript test framework. The browser code stays thin: it renders what
  the server sends and sends actions back. One test checks the static files are
  served.
- Manual check before handing over: build the image, run the compose file,
  connect to the simulated outstation, run scans, operate a point, download
  both logs, open the pcap in Wireshark.

## Left to the builder

- Exact visual design within the split layout (Karl chose the layout, not the
  styling). Dense, readable, monospace for data, works on a laptop screen.
- Websocket message schema, module split inside `dnp3.web`.
- Highlighting bytes for a selected tree node (nice to have).
- Whether scans use `run_polls()` or a web-side scheduler (see Scans).
- How much of the decode tree to expand by default.
