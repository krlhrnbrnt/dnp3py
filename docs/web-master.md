# Web master

A browser GUI for dnp3py's master, made for exploratory testing of one
outstation: connect over TCP or UDP, run scans and manual reads, send controls,
and watch every frame on the wire.

The page has **no login**. Anyone who can reach its port can connect to the
outstation and operate its outputs. Run it only on a network you trust.

## Run it

With Docker, from the repository root:

```bash
docker build -f docker/web/Dockerfile -t dnp3py-web .
docker run --rm -p 8080:8080 -v dnp3-web-data:/data dnp3py-web
```

Without Docker:

```bash
pip install 'dnp3py[web]'
python -m dnp3.web --port 8080
```

Then open http://localhost:8080.

| Option | Default | Meaning |
|---|---|---|
| `--host` | `0.0.0.0` | Address the page listens on. |
| `--port` | `8080` | Port the page listens on. |
| `--data-dir` | `$DNP3_WEB_DATA`, else `./dnp3-web-data` | Folder for `settings.json` and `profile.json`. The image sets `/data`. |
| `--max-frames` | `50000` | Frames and events kept in the log; the oldest are dropped. |

### Try it against a simulated outstation

`docker/web/compose.yaml` runs the page next to dnp3py's MESA outstation
simulator on one Docker network:

```bash
docker compose -f docker/web/compose.yaml up --build
```

Open http://localhost:8080, set the outstation to `outstation`, port `20000`,
master address 1 and outstation address 10, and press Connect.

### Reaching your outstation

- **Outstation in another container.** Put both containers on one Docker
  network and use the outstation's container or service name as the host.
- **Outstation on your LAN.** Use its IP address. A container reaches the LAN
  through Docker's default network; nothing extra is needed for TCP.
- **UDP with unsolicited responses.** Many outstations send unsolicited
  responses to a fixed master port rather than back to the port a request came
  from. Set "Local UDP port" to that port and publish it as UDP
  (`-p 20000:20000/udp`), or run the container with `--network host` on Linux.

## Using the page

**Top bar.** Choose TCP or UDP, the outstation's host and port, and the master
and outstation link addresses. "On connect" chooses the startup steps the
master runs after connecting: disable unsolicited reporting, sync time, an
integrity poll, and enable unsolicited reporting. The badges next to the
buttons are the internal indication (IIN) bits of the latest response. Bits
that say a request was refused or the device is unwell are shown in red.

By default the page never connects by itself. If the link drops, it goes
offline, shows why, and waits for Connect. With "Reconnect automatically"
ticked, a failed connect or a dropped link is retried: first after 1 second,
then twice as long after each failed attempt, up to 1 minute. The state badge
counts down to the next attempt, and "Stop retrying" ends the retries. The
points keep their last values across an automatic reconnect; a Connect starts
them afresh. Either way, reads and controls that were waiting when the link
dropped fail instead of being sent after the next connect.

**Reads and actions.** Integrity poll, class 1, 2 or 3 polls, a read of one
group and variation over an index range, enable or disable unsolicited
reporting, time sync, clear restart, delay measure, and warm or cold restart.
Delay measure shows the round trip, the outstation's reported turnaround and
the one-way delay a time sync would correct by. A restart asks for
confirmation first and shows the restart time the outstation announces; a TCP
outstation usually drops the link while it restarts, so connect again after
that time. The master does not answer IIN bits
on its own: when the outstation reports a restart or asks for time, the badge
shows it and you choose what to send.

While a read, action or control runs, its button shows a spinner and cannot be
pressed again; when it ends the button shows a ✓ or ✗ for a moment. A note next
to the Stats button names the request running, or the last one finished with its
✓ or ✗, which also covers requests picked from a menu. A control counts as
failed when the outstation refuses any of its points, not only when nothing came
back.

**Stats.** Counts of what crossed the link: connects and link drops, frames
sent and received, bad frames (bytes that are no frame, or a frame failing its
CRC), requests, responses, unsolicited responses and confirms, timeouts,
requests the outstation refused (its IIN said it did not carry them out), and
fragments that would not decode or whose objects were cut short. Response time
runs from a request leaving the master to the first fragment of its answer,
as last, minimum, average and maximum. The counts run across connections, so a
long test can be read at the end; "Reset" starts them again. When something
went wrong, such as a timeout or a refused request, the Stats button says so in
red.

**Scans.** Each row polls on its own interval while connected. A new
connection starts every scan's timer from zero, so scans missed while offline
are skipped. Changes apply at once and are saved with the connection settings.

**Points.** One tab per point type, filled from whatever the outstation
reports. A row flashes when its value or flags change. Clicking a row selects
the frame that last carried it and opens the point in the Point tab of the
bottom panel (see below). With the table focused, the up and down arrow
keys move to the previous or next row and act as a click on it.
An octet string made only of printable ASCII
shows as quoted text, such as `"MyStation"`; any other shows as hex. A value
sent as a 32-bit float is shown with the digits that float holds, so 12.3 reads
12.3 rather than 12.300000190734863; hover it to see the value as received.
A point the latest integrity poll did not report is shown stale, in
muted italics, until it is reported again: its value is the last one known.
An outstation may leave some points out of class 0 on purpose; a range read
refreshes those. While the link is down every value is shown that way.
The search box narrows the tab to points whose index, profile name or
description contains the text, ignoring case; while it holds text, each tab
counts only its matching points. The list next to it filters the points:

- *Needs a look:* stale points, points with a bad flag (comm lost, remote or
  local forced, over range, reference error, restart), and points reported with
  flags but without ONLINE.
- *Not reported:* profile points the outstation has not reported.
- *Not in profile:* reported points the profile does not list.

The last two need a loaded profile. While a filter is on, the list is
highlighted and each tab counts the points it keeps. The page remembers the
filter.

**Bottom panel.** Under the points sits one panel with three tabs, always in
the same order: Point, Frames and Commands. Under the tab row, a bar holds the
tools of the tab showing; the arrow at the far right of the tab row collapses
the panel to that row and expands it again. Drag the bar between the points and the panel
to resize it, or focus the bar and press the up and down arrow keys. The panel
starts at 40% of the window height, and the points take the rest. The panel
keeps one height for all three tabs. The page remembers the tab, whether the
panel is collapsed and the history view (table or trend), so they are the same
after a reload.

Picking a point opens it and switches to the Point tab. If the Commands tab is
showing, it stays there and only the point changes, so you can pick several
points in a row and watch the log. If the panel is collapsed, picking a point
leaves it collapsed, so stepping through points with the arrow keys does not
keep opening it. Clicking a tab or a frame number expands it. While a point is
open, the Point tab carries its short name, such as `BO 0`. The × at the end of
the tab's bar closes the point, and so does Delete while the tab has focus.
Frames keep arriving while another tab is showing; returning to Frames shows
the newest, unless the log is paused.

**Point tab.** The bar names the open point in full: its type and index, its
profile name and its latest value with units, state name and flags. A long
name wraps rather than being cut. Below it is every report of the point, newest first: when
the master received it, value, flags, the event time the outstation stamped on
it, whether it came from a static read, an event read or an unsolicited
response, the object it arrived in, and the frame number. Clicking a report
selects its frame in the Frames tab. "CSV" downloads the history, with times in UTC.
For an output, each control sent to it at the outstation you are connected to
sits among the reports, shaded: when it was sent, the command, the mode, the
outstation's status (red on failure) and links to its frames, so the status the
point reported back follows the command that caused it. The bar counts what the
table holds, such as "12 reports, 2 commands".
The server keeps the latest 1000 reports of each point; Connect starts the
history afresh, an automatic reconnect keeps it.

**Trend.** For analog and counter points, "Trend" in the Point tab's bar plots
the same reports over time; it leaves the controls out. The value steps from report to report, since it
holds until the next one. Events (including unsolicited ones) are filled dots,
static reads hollow dots. A report sits at the event time the outstation
stamped on it, or at the time the master received it when it has none.

- *Missed events.* An outstation measures a change against the value it last
  reported as an event, and an integrity poll reads events before static data.
  So a static read whose value moved away from the last event value, with no
  event reporting it, is drawn as a red diamond: "change with no event". Type
  the point's deadband into "Deadband" and only changes larger than that are
  marked. The band it draws around each event value is where the value may
  wander without an event.
- *Deadband behaviour.* The header shows the smallest change between two
  consecutive event values, which should not be below the deadband.
- *Timestamp jitter.* The lower panel plots, for each report with an event
  time, how long after that time the master received it, in ms; the header
  gives its minimum, median and maximum. A negative value means the
  outstation's clock runs ahead of the master's.

Hover a report for its details; click it to select its frame in the Frames tab.

**Point profile.** "Load profile" in the Profile menu reads the outstation's
DNP3 Device Profile (the DNP3 XML schema file) and makes its point list the
expected point set.
Every profile point appears in its tab at once with its name, description (as
a tooltip) and units, and shows "—" until the outstation reports it. A reported
point the profile does not list is marked "not in profile". With a profile
loaded, each tab shows reported/expected profile points, such as `12/40`, and
`+N` for reported points the profile does not list; hover the tab for the
breakdown. Analog points with a
scale factor or offset get a Scaled column (raw × scaleFactor + scaleOffset)
next to the raw value, and binary points with state names show the name next
to the value. A profile output has a Write… button even before
the outstation has reported it. "Clear profile" removes the profile.

Only the data points list is read. Each element inside a list's `dataPoints` is
a point (`dataPoint` in older schema versions, `binaryInput`, `analogInput` and
so on in 2.11). From each point it reads `index`, `name`, `description`,
`units`, `scaleFactor`, `scaleOffset`, `nameState0`, `nameState1`, and
`frozenCounterExists` (which adds the point to the frozen counter tab). A file
with a DOCTYPE, larger than 10 MB, or listing an index twice in one point list
is refused, and the current profile stays.

**Controls.** CROB operations (latch on and off, pulse on and off, trip,
close) on binary outputs, or a value on an analog output in one of the four
group 41 variations. Select-before-operate or direct operate. An octet string
(group 110) is set with a WRITE of printable ASCII text, 1 to 255 characters;
the WRITE response carries no value, so the point is then read back and the
table shows what the outstation stored. Controls can be sent from a point's row
or from "Write to index" above the points, and both are listed in the Commands
tab's log and among the point's reports. The
buttons are disabled while the link is not online.

*From the row.* The Binary outputs, Analog outputs and Octet strings tabs have
a "Write" column right after the value. Its "Write…" button opens a box under
the row with only that point's fields, already filled in, and its name from the
profile (or "not in profile"). Pressing "Write…" does not pick the row: the
selected point and the tab showing stay as they are. Next to the button, ✓ or ✗
shows how the newest control sent to that point at the outstation you are
connected to went; hover it for the command, mode and result.

- A binary output gets a button per operation, which sends at once. "More
  options" holds every operation, the on time, off time and count, and "Select
  before operate"; its "Send" sends the operation picked there.
- An analog output gets a value box, filled in with the point's current value,
  and "Send". "More options" holds the variation it is sent as and "Select
  before operate". The variation is "Automatic" unless you pick one: a whole
  number that fits a 32-bit integer goes as a 32-bit integer, a value typed
  with a decimal point or exponent (4.6, 4.0, 1e3) or too large for 32 bits as
  a 32-bit float, and one too large for that as a 64-bit float. The box shows
  which, such as "as 32-bit float", next to the value.
- An octet string gets a text box and "Write".

Enter sends what the box shows. Below the fields the box shows "Running…" while
a control runs, then ✓ or ✗, the result and links to its frames. The box stays
open, so you can send again. Escape or its × closes it; a box under a row also
closes on a click outside it, on switching tab or when the row is filtered away. Only one box is open at a time.

Which operations a binary output offers:

- If the loaded profile lists the point's `supportedControlOperations`, one
  button per supported operation, in the order latch on, latch off, pulse on,
  pulse off, close, trip.
- Otherwise two buttons: the last two different operations sent to that point,
  filled up from latch on and latch off, always in the order latch on, latch
  off, pulse on, pulse off, close, trip so the buttons never swap places. An
  operation is remembered only once it has been sent. This is kept in the
  browser per outstation (host, port and address) and point, so it survives a
  reload.

An operation button sends the on time, off time and count under "More options".
The mode comes from the profile when it allows only one of select-before-operate
and direct operate for the point, and "Select before operate" is then hidden;
otherwise it follows that box. A point the profile does not describe
is controlled the same way, with the latest operations and that box's mode.

*Write to index.* The "Write to index" menu next to the point search takes an
output type and any index, reported or not, and opens the same box in the menu.

*Commands tab.* The log of every control sent, newest first: time, point, command, mode,
result and the frames involved. The result is the outstation's status code for
each point, or the error when nothing was sent or answered; failures are shown
in red. Frame numbers in the log open that frame in the Frames tab. For an
octet string the frames end at the WRITE response, not the read-back. Frames
logged while a control ran can include another request's, such as a scan.

The server keeps the latest 200 controls, for every outstation, until it
restarts, so the log survives a page reload and is the same in every open
browser. Entries for another outstation than the one configured show
"@ host:port/address" after the point. "Clear" in the tab's bar empties the
log for everyone and removes the ✓ and ✗ marks.

**Frame log.** The Frames tab shows every frame sent and received, plus link
events, with time, gap, direction, length and a one-line summary. The gap is
the time since the frame before it, sent or received, even when the direction
filter or search hides that frame; a response's gap is how long the
outstation took to answer. Received frames
are ochre and sent frames cobalt. Select a frame to see its link, transport and application layers
and its bytes. Pointing at a line of the decode marks the bytes it describes,
and pointing at a byte marks the line that covers it; the link CRCs belong to
no line. Object lines mark their bytes only when the fragment fits in one
frame. A fragment spread over several frames is decoded on the frame
that completes it. Bytes that are not a valid frame are kept and marked in red.

**Downloads.** "Download text" saves the log with decodes and hex dumps.
"Download for Wireshark" saves a capture file. Each frame is wrapped in
synthetic IPv4 and TCP or UDP headers with the real ports, so Wireshark's DNP3
dissector decodes it without "Decode As". Hosts given by name appear as
192.0.2.1 (master) and 192.0.2.2 (outstation).

## What is saved

The connection settings and the scan table are saved to `settings.json` in the
data folder. A loaded profile's points are saved to `profile.json` there and
come back after a restart. Point values and the log live in memory only; download the log to
keep it. If `settings.json` is unreadable, the page starts with defaults and
says so.
