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
integrity poll, and enable unsolicited reporting. The badges show the internal
indication (IIN) bits of the latest response.

By default the page never connects by itself. If the link drops, it goes
offline, shows why, and waits for Connect. With "Reconnect automatically"
ticked, a failed connect or a dropped link is retried: first after 1 second,
then twice as long after each failed attempt, up to 1 minute. "Stop retrying"
ends the retries. The points and their history are kept across an automatic
reconnect; Connect starts them afresh. Either way, reads and controls that
were waiting when the link dropped fail instead of being sent after the next
connect.

**Reads and actions.** Integrity poll, class 1, 2 or 3 polls, a read of one
group and variation over an index range, enable or disable unsolicited
reporting, time sync, clear restart, delay measure, and warm or cold restart.
Delay measure shows the round trip, the outstation's reported turnaround and
the one-way delay a time sync would correct by. A restart shows the restart
time the outstation announces; a TCP outstation usually drops the link while it
restarts, so connect again after that time. The master does not answer IIN
bits on its own: when the outstation reports a restart or asks for time, the
badge shows it and you choose what to send.

A note next to the Stats button names the request running, or the last one
and whether it succeeded. A control counts as failed when the outstation
refuses any of its points, not only when nothing came back.

**Stats.** Counts of what crossed the link: connects and link drops, frames
sent and received, bad frames (bytes that are no frame, or a frame failing its
CRC), requests, responses, unsolicited responses and confirms, timeouts,
requests the outstation refused (its IIN said it did not carry them out), and
fragments that would not decode or whose objects were cut short. Response time
runs from a request leaving the master to the first fragment of its answer,
as last, minimum, average and maximum. The counts run across connections, so a
long test can be read at the end; "Reset" starts them again.

**Scans.** Each row polls on its own interval while connected. A new
connection starts every scan's timer from zero, so scans missed while offline
are skipped. Changes apply at once and are saved with the connection settings.

**Points.** One tab per point type, filled from whatever the outstation
reports. Clicking a row opens the point in the Point tab and selects the frame
that last carried it; the up and down arrow keys step through the rows.

- An octet string of printable ASCII shows as quoted text; any other as hex.
- A value sent as a 32-bit float is shown with the digits that float holds, so
  12.3 reads 12.3 rather than 12.300000190734863; hover it for the value as
  received.
- A point the latest integrity poll did not report is shown stale until it is
  reported again; its value is the last one known. An outstation may leave
  some points out of class 0 on purpose; a range read refreshes those. While
  the link is down every value is stale.

The search box matches index, profile name or description. The filter list
next to it keeps:

- *Needs a look:* stale points, points with a bad flag (comm lost, remote or
  local forced, over range, reference error, restart), and points reported with
  flags but without ONLINE.
- *Not reported:* profile points the outstation has not reported.
- *Not in profile:* reported points the profile does not list.

The last two need a loaded profile.

**Bottom panel.** Below the points are three tabs: Point, Frames and Commands.
Picking a point switches to the Point tab, except from Commands, which stays
put so you can pick points and watch the log.

**Point tab.** Every report of the open point, newest first: when the master
received it, value, flags, the event time the outstation stamped on it, whether
it came from a static read, an event read or an unsolicited response, the
object it arrived in, and the frame number. For an output, the controls sent to
it sit among the reports, so the status the point reported back follows the
command that caused it. Clicking a row selects its frame. "CSV" downloads the
history, with times in UTC. The server keeps the latest 1000 reports of each
point.

**Trend.** For analog and counter points, "Trend" plots the reports over time.
A report sits at the event time the outstation stamped on it, or at the time
the master received it when it has none. Events are filled dots, static reads
hollow.

- *Missed events.* An outstation measures a change against the value it last
  reported as an event, and an integrity poll reads events before static data.
  So a static read whose value moved away from the last event value, with no
  event reporting it, is marked "change with no event". Type the point's
  deadband into "Deadband" and only changes larger than that are marked.
- *Deadband behaviour.* The header shows the smallest change between two
  consecutive event values, which should not be below the deadband.
- *Timestamp jitter.* The lower plot shows, for each report with an event
  time, how long after that time the master received it, in ms, with minimum,
  median and maximum. A negative value means the outstation's clock runs ahead
  of the master's.

**Point profile.** "Load profile" in the Profile menu reads the outstation's
DNP3 Device Profile (the DNP3 XML schema file) and makes its point list the
expected point set. Every profile point appears at once with its name,
description and units, and shows "—" until the outstation reports it. Each tab
shows reported/expected profile points, such as `12/40`, and `+N` for reported
points the profile does not list. Analog points with a scale factor or offset
get a Scaled column (raw × scaleFactor + scaleOffset), and binary points with
state names show the name. Profile outputs can be written before the
outstation has reported them.

Only the data points list is read. Each element inside a list's `dataPoints` is
a point (`dataPoint` in older schema versions, `binaryInput`, `analogInput` and
so on in 2.11). From each point it reads `index`, `name`, `description`,
`units`, `scaleFactor`, `scaleOffset`, `nameState0`, `nameState1`,
`supportedControlOperations` (operations and select or direct mode), and
`frozenCounterExists` (which adds the point to the frozen counter tab). A file
with a DOCTYPE, larger than 10 MB, or listing an index twice in one point list
is refused, and the current profile stays.

**Controls.** CROB operations (latch on and off, pulse on and off, trip,
close) on binary outputs, or a value on an analog output in one of the four
group 41 variations, as select-before-operate or direct operate. An octet
string (group 110) is set with a WRITE of printable ASCII text, 1 to 255
characters; the WRITE response carries no value, so the point is then read back
and the table shows what the outstation stored.

*From the row.* The Binary outputs, Analog outputs and Octet strings tabs have
a "Write…" button on each row. Next to it, ✓ or ✗ shows how the latest control
to that point went; hover it for the details.

- A binary output gets a button per operation, which sends at once. "More
  options" holds every operation, the on time, off time and count, and "Select
  before operate".
- An analog output gets a value box, filled with the current value. Unless you
  pick a variation under "More options", it is chosen from what you type: a
  whole number that fits a 32-bit integer goes as a 32-bit integer; a value
  with a decimal point or exponent (4.6, 4.0, 1e3), or too large for 32 bits,
  as a 32-bit float; one too large for that as a 64-bit float. The box shows
  which.
- An octet string gets a text box.

The box shows the result and links to its frames, and stays open so you can
send again.

Which operations a binary output offers:

- If the loaded profile lists the point's `supportedControlOperations`, those.
- Otherwise the last two different operations sent to that point, starting
  from latch on and latch off. This is remembered in the browser per
  outstation and point.

The mode comes from the profile when it allows only one of select-before-operate
and direct operate for the point; otherwise from "Select before operate".

*Write to index.* The "Write to index" menu next to the point search writes to
any output type and index, reported or not.

*Commands tab.* Every control sent, newest first: time, point, command, mode,
result and the frames involved. The result is the outstation's status code for
each point, or the error when nothing was sent or answered. For an octet string
the frames end at the WRITE response, not the read-back. Frames logged while a
control ran can include another request's, such as a scan. The server keeps the
latest 200 controls, for every outstation, until it restarts, so every open
browser sees the same log. "Clear" empties it for everyone.

**Frame log.** The Frames tab shows every frame sent and received, plus link
events, with time, gap, direction, length and a one-line summary. The gap is
the time since the previous frame in either direction, even when a filter hides
it, so a response's gap is how long the outstation took to answer. Select a
frame to see its link, transport and application layers and its bytes;
pointing at a decode line marks its bytes, and the other way round. A fragment
spread over several frames is decoded on the frame that completes it. Bytes
that are not a valid frame are kept and marked.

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
