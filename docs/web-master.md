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
the frame that last carried it and opens the point's history under the table.
With the table focused, the up and down arrow keys move to the previous or
next row and act as a click on it.
Clicking a binary or analog output or an octet string also fills in the
control form. An octet string made only of printable ASCII
shows as quoted text, such as `"MyStation"`; any other shows as hex.
A point the latest integrity poll did not report is shown stale, in
muted italics, until it is reported again: its value is the last one known.
An outstation may leave some points out of class 0 on purpose; a range read
refreshes those. While the link is down every value is shown that way.
The search box narrows the tab to points whose index, profile name or
description contains the text, ignoring case; while it holds text, each tab
counts only its matching points.

**Point history.** Every report of the selected point, newest first: when
the master received it, value, flags, the event time the outstation stamped on
it, whether it came from a static read, an event read or an unsolicited
response, the object it arrived in, and the frame number. Clicking a report
selects its frame in the log. "CSV" downloads the history, with times in UTC.
The server keeps the latest 1000 reports of each point; Connect starts the
history afresh, an automatic reconnect keeps it. The history sits in its own band above the frame
log. Drag the bar above the history to resize it, and the bar above the frame
log to resize the log; either takes its space from the points, so the other
keeps its height.

**Trend.** For analog and counter points, "Trend" in the history header plots
the same reports over time. The value steps from report to report, since it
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

Hover a report for its details; click it to select its frame in the log.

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
to the value. Clicking a profile output fills in the control form even before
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
group 41 variations. Select-before-operate or direct operate. The result for
each point is listed with the outstation's status code. An octet string (group
110) is set with a WRITE of printable ASCII text, 1 to 255 characters; the
WRITE response carries no value, so the point is then read back and the table
shows what the outstation stored.

**Frame log.** Every frame sent and received, plus link events, with time,
direction, length and a one-line summary. Received frames are ochre and sent
frames cobalt. Select a frame to see its link, transport and application layers
and its bytes. A fragment spread over several frames is decoded on the frame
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
